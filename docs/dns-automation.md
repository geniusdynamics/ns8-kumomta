# DNS automation across the mail stack

Every mail domain needs DNS records: DKIM keys, SPF, DMARC, TLS-RPT, a
return path, MX, mail client discovery, report authorization. This guide
explains how the modules of the stack publish them at the DNS host
automatically, how a client portal does the same for customers, and how
certificates are validated.

Two community modules do the DNS work; ours call them:

| Module | What it is |
|---|---|
| [ns8-dnshelper](https://github.com/danb35/ns8-dnshelper) ([user guide](https://github.com/danb35/ns8-dnshelper/blob/master/docs/USER-GUIDE.md)) | Holds the DNS host credentials and changes records through [libdns](https://github.com/libdns/libdns): ClouDNS, deSEC, DigitalOcean, Gandi, GoDaddy, Google Cloud DNS, Hetzner, IONOS, Linode, name.com, OVHcloud, Porkbun, PowerDNS (and the ns8-powerdns zones, adopted automatically), Route 53, Vultr, RFC 2136 (BIND, Technitium) and others. Modules ask it to change records; an **access rule per module** says which zones, names and types (default deny). Snapshots before every change, an audit log, a record owner index |
| [ns8-dnsapi](https://github.com/danb35/ns8-dnsapi) ([user guide](https://github.com/danb35/ns8-dnsapi/blob/master/docs/USER-GUIDE.md)) | An HTTPS API in front of dnshelper for software **outside** the cluster: a client portal acting for customers (tenants, keys, zones per tenant), customers' scripts, ACME DNS-01 clients |

Neither is required: without them every module shows the records to add by
hand, as before.

## Who writes what

| Module | Records | Turn it on | Access rule in dnshelper (*Access* page) |
|---|---|---|---|
| ns8-kumomta | per sending domain: DKIM, SPF, DMARC, TLS-RPT, return path CNAME (`bounces.<domain>`) | Forwarding page, *Publish the DNS records* (`dns_publish`); `publish-dns-records` action | `module/kumomtaN`, names `@`, `*._domainkey`, `_dmarc`, `_smtp._tls`, `bounces`, types `TXT`, `CNAME` |
| [ns8-mailcow](https://github.com/geniusdynamics/ns8-mailcow) | MX, SPF, DKIM, DMARC, TLS-RPT, `autoconfig`/`autodiscover` CNAMEs, `_autodiscover._tcp` SRV | *Mail domains* page (`configure-mail-domains`, `dns_publish`) | preset *Mail server* for `module/mailcowN`, plus `_smtp._tls` |
| [ns8-carbonio](https://github.com/geniusdynamics/ns8-carbonio) | MX, SPF, DKIM, DMARC, TLS-RPT | *Mail domains* page | preset *Mail server* for `module/carbonioN`, plus `_smtp._tls` |
| [ns8-postal](https://github.com/geniusdynamics/ns8-postal) | domain verification TXT, SPF, DKIM, return path CNAME (`psrp.<domain>`), DMARC, TLS-RPT; MX listed only | *Mail domains* page | `module/postalN`, names `@`, `*._domainkey`, `_dmarc`, `_smtp._tls`, `psrp`, types `TXT`, `CNAME` |
| [ns8-parsedmarc](https://github.com/geniusdynamics/ns8-parsedmarc) | report authorization `<domain>._report._dmarc.<report domain>` for every tenant domain | Settings, *Publish the report authorization records* (`dns_publish`) | `module/parsedmarcN`, zone of the report domain, names `*._report._dmarc`, type `TXT` |
| [ns8-checkdmarc](https://github.com/geniusdynamics/ns8-checkdmarc) | none: reads which zone dnshelper manages and which module wrote each record, to say where to fix a failed check | always (role `dnsreader`) | optional: `module/checkdmarcN`, *Read only*, names `*`, types `*` |

For a mail domain below the zone (`mail.example.org` in the zone
`example.org`), add the same names with the subdomain (`*._domainkey.mail`,
`_dmarc.mail`, `mail`...), or `*` for the names.

The images ask for the role (`dnshelper@cluster:dnswriter`, checkdmarc
`dnshelper@cluster:dnsreader`); core grants it when dnshelper is installed,
before or after the module. The rule is the administrator's decision.

### How records are written

All of them use the same rules (`pypkg/maildns.py`, one file shared by the
modules):

- **The module's own record is replaced** when it changes: the DKIM key at
  its selector (key rotation, a new selector). Other values at that name
  that do not start with `v=DKIM1` stay.
- **Shared records are only added when missing**: SPF, DMARC, TLS-RPT, MX,
  CNAMEs. For TXT, "missing" means no value starting the same way
  (`v=spf1`, `v=DMARC1`...), so a site verification TXT at the apex does not
  block SPF, and an SPF or DMARC record written by hand is never changed: it
  is reported as *another value is published*, with that value.
- **Listed only**: records that could break mail elsewhere (the MX of a
  Postal domain whose mail is received by another server).
- A CNAME is never added beside other records; a name that is a CNAME gets
  nothing else.
- Every write goes through dnshelper's `apply-changes` (one planned change
  per zone, snapshot first, audit line with the module).
- Records are written when they change, and checked again once a day.
  Removing a module removes nothing: dnshelper's Records page lists the
  records of a removed module, to delete or keep.
- *Preview* (`publish-dns-records` with `{"dry_run": true}`) reports what
  would change and writes nothing.

The state of each record (in sync, added, replaced, another value, conflict)
shows on the module's domain page, and in `list-domains`.

## Setting it up

1. Install dnshelper: enable the NethForge repository (*Settings > Software
   repositories*), then *Software center > dnshelper*.
2. *Zones > Add zone*: pick the DNS host, give a token **limited to the
   zones** dnshelper should manage, pick the zone. The wizard checks what
   the DNS host can do there.
3. *Access > Add rule* for each module, with the names and types of the
   table above (or the *Mail server* preset).
4. In each module, turn on publication, then *Preview* and *Publish now*.
5. Check: the module's domain page shows *In sync*; dnshelper's Records page
   tags each record with the module that wrote it; *Check propagation*
   (dnshelper, row menu) asks the authoritative name servers directly;
   ns8-checkdmarc confirms the whole policy (SPF lookups, DMARC, DKIM, MX
   STARTTLS, MTA-STS, TLS-RPT, DNSSEC).

## DMARC reports end to end

1. ns8-parsedmarc: set *Report addresses* (`dmarc@reports.example.net`,
   `tls@reports.example.net`) and a mailbox it reads, or a KumoMTA inbound
   rule with the `parsedmarc` action for those addresses.
2. The mail modules: *DMARC reports module* = that parsedmarc instance, and a
   tenant. Their domains join the tenant (`dmarc-domains-changed`), and the
   DMARC and TLS-RPT records they create carry its report addresses.
   KumoMTA uses its own `dmarc_reports_address` and `tls_reports_address`.
3. ns8-parsedmarc with *Publish the report authorization records*: the
   report domain authorizes each tenant domain, without which report senders
   drop the reports.
4. ns8-checkdmarc with the same modules as sync sources monitors every
   domain, and its DMARC check verifies the `rua` and its authorization.

## Client portal

A portal (Blesta, WHMCS or our own) uses three APIs:

| Step | API |
|---|---|
| Customer adds a sending domain | KumoMTA integration API: `POST /api/v1/domains` (docs/api.md); the answer lists the records |
| Records written | in a zone dnshelper manages: KumoMTA itself with `dns_publish` on (nothing for the portal to do); at the customer's own DNS host: ns8-dnsapi |
| Customer's own DNS host | ns8-dnsapi `POST /v1/zones` with the customer's DNS host credentials (`GET /v1/providers` lists the fields to ask) and their tenant, then the records with `POST /v1/zones/{zone}/changes`; or `POST /v1/zones/provision` to write them once without keeping the credentials |
| Customer edits DNS in the portal | ns8-dnsapi tenant zones: `GET .../records` (records written by a module carry `owned_by`: show them as managed), `POST .../changes` with a dry run first |
| Domain verified | KumoMTA `POST /api/v1/domains/<domain>/validate` (its DNS check), then sending is allowed (`require_verified_domains`) |
| Domain health page | ns8-checkdmarc `GET /api/v1/check/<domain>?format=summary` (score, problems), `POST /api/v1/domains/<domain>/check` after a fix |
| Propagation | ns8-dnsapi `GET /v1/zones/{zone}/propagation?name=&type=` |

The portal holds one dnsapi operator key and acts for the logged-in
customer: check that a zone belongs to that customer before every call
(`GET /v1/zones` gives each zone's tenant). Customers who script their DNS
get a tenant key (`POST /v1/tenants/{id}/keys`), limited to their zones.
See the dnsapi user guide, *Connecting a billing or client portal*.

## Certificates (ACME DNS-01)

| Module | Certificate | DNS-01 needed |
|---|---|---|
| ns8-kumomta, ns8-checkdmarc, ns8-parsedmarc | Traefik route of the module | no |
| ns8-mailcow | Traefik routes of the host and of `autodiscover`/`autoconfig` of each domain | no |
| ns8-carbonio | Traefik route; the same certificate is installed for SMTP, IMAP and POP3 | no |
| ns8-postal | Traefik routes of the host and the track domains | no |

NS8's Traefik gets certificates with HTTP-01 or TLS-ALPN-01 only
(`set-acme-server`): no module of the stack needs DNS-01 today, and a
wildcard certificate cannot be requested inside the cluster. DNS-01 is still
useful:

- **Systems outside the cluster**, or inside the network and unreachable from
  the internet (a NAS, a hypervisor, a firewall, an internal web server):
  point their ACME client at ns8-dnsapi, which writes the `_acme-challenge`
  TXT records through dnshelper. lego (`httpreq`), acme.sh (`acmeproxy`),
  Caddy (`acmeproxy`) and certbot are covered in the dnsapi user guide,
  *Certificates for other systems*. Give each a key restricted to its own
  `_acme-challenge` names.
- **A module that gets its own certificates** (none in this stack): dnshelper
  has an access rule preset *Certificates (ACME DNS-01)* (names
  `_acme-challenge`, `_acme-challenge.*`, type `TXT`).

## Without dnshelper

Nothing changes: the domain pages list every record with its value and
purpose, `list-domains` returns them for any reader, and the checks
(KumoMTA `validate-domain`, ns8-checkdmarc) tell when they are published.
