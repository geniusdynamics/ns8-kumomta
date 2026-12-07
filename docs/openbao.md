# OpenBao / Vault

The module can read the secrets of KumoMTA from an OpenBao or HashiCorp
Vault KV version 2 store instead of local files.

## What lives where

| Secret | Local file (OpenBao off) | OpenBao path (OpenBao on) |
|---|---|---|
| DKIM private key | `state/dkim/<domain>/<selector>.key` (0600) | `<mount>/<path>/dkim/<domain>/<selector>` |
| Smarthost password | `state/secrets/smarthost_password` (0600) | `<mount>/<path>/smarthost` |
| Webhook bearer token | `state/secrets/webhook_token` (0600) | `<mount>/<path>/webhook` |
| Webhook signing secret | `state/secrets/webhook_signing_secret` (0600) | `<mount>/<path>/webhook_signing` |
| Password of a manual cluster throttle store | `state/secrets/cluster_redis_password` (0600) | `<mount>/<path>/cluster_redis`, shared by the instances using the same path ([cluster.md](cluster.md)) |
| Event streaming passwords granted by ns8-nats and ns8-kafka | `state/secrets/events_nats_password`, `state/secrets/events_kafka_password` (0600) | `<mount>/<path>/events_nats`, `<mount>/<path>/events_kafka`; granted again, not copied, when OpenBao is turned off or its path changes ([events.md](events.md)) |

Each OpenBao secret holds the value in the field named by `vault_key`
(`key` when empty). The pasted `VAULT_ADDR` and `VAULT_TOKEN` are stored in
`state/openbao.env` (0600). The pair in effect (the provisioned token, else
the pasted one, see [Provisioned token](#provisioned-token)) is written to
`state/openbao-kumod.env` (0600) and passed to kumod through its
environment (`EnvironmentFile` of `kumomta.service`); a change restarts
kumod. Tokens are never written in the policy or returned by an action
(`get-configuration` returns `vault_token_set` only).

The module's own credentials (HTTP API, SMTP AUTH hashes, metrics
password, integration credentials) always stay local, so the MTA keeps
working when OpenBao is unreachable.

## Turn it on

OpenBao page, or:

```
api-cli run module/kumomta1/configure-module --data '{
  "vault_enabled": true,
  "vault_address": "https://openbao.example.org",
  "vault_token": "s.xxxx",
  "vault_mount": "secret",
  "vault_path": "kumomta",
  "vault_key": ""
}'
```

New secrets saved from the UI are written to OpenBao (the token needs write
access). `generate-dkim-key` writes new keys to OpenBao, and moves an
existing local key there: the private key then leaves the volume, only the
public key stays on disk for the DNS record.

## Provisioned token

Instead of a pasted token, the module can get **its own token** from an
[ns8-openbao](https://github.com/geniusdynamics/ns8-openbao) instance of the
cluster (client provisioning, ns8-openbao 1.3.0 or later,
[its client-provisioning guide](https://github.com/geniusdynamics/ns8-openbao/blob/main/docs/client-provisioning.md)).
The module requests the role with `openbao@any:secretsclient`.

1. On ns8-openbao: enable *Client provisioning* (and `vpn_api` for modules on
   other nodes), then run `openbao-client-provisioner create` once with an
   administrator token.
2. Here:

   ```
   api-cli run module/kumomta1/configure-module --data '{
     "vault_enabled": true, "vault_auth": "provisioned", "vault_provider": "openbao1"}'
   ```

   The module records a pending request; `get-openbao-client-status` shows
   `pending`.
3. On ns8-openbao, approve `kumomta1` (*Client modules* page). For a
   [cluster](cluster.md) of KumoMTA instances, also approve the group the
   module asks for (`kumomta-<store>-peers`, `group` in
   `get-openbao-client-status`): the peers then share DKIM keys and the
   manual store password under `ns8-kv/groups/<group>`.
4. `kumomta-openbao-client.timer` (hourly) provisions the token;
   `request-openbao-access` does it at once.

How it works (`imageroot/pypkg/openbao_client.py`):

- `provision-client` returns response-wrapped tokens (single use, 120
  seconds). The module checks their `creation_path` with
  `sys/wrapping/lookup`, unwraps them, and stores the tokens in
  `state/openbao-client/` (0600, directory 0700). They are never backed up
  nor cloned: a restored or cloned instance has a new module ID and asks
  for its own approval.
- Secrets go to `ns8-kv/modules/<module id>/` (mount `ns8-kv`), with the
  same names as above. When the backend changes (pasted token to
  provisioned, or another path), the module copies the existing secrets to
  the new path (`openbao_migration_incomplete` lists what failed); the event
  streaming passwords are granted again instead.
- The timer renews the tokens every 8 hours (period 24 hours), provisions
  new ones after about 25 days (explicit maximum TTL 30 days) or after a
  403, and revokes the old ones once the new ones are stored.
- Fallback: when provisioning is disabled or the approval revoked, the
  tokens are dropped and the module uses the pasted token, if any, else its
  local files (`openbao_client_dropped`). When OpenBao does not answer, the
  stored tokens are kept and the timer tries again: there is no automatic
  switch to local copies, see [dependencies.md](dependencies.md#openbao).
- After a restore the new module ID reads `ns8-kv/modules/<new id>`: keys
  stored under the old module ID must be copied by an OpenBao administrator,
  or shared through a group ([operations.md](operations.md#restore-order)).

`get-openbao-client-status` (reader) returns the approval status, the
requested and granted groups, `vault_effective` (`provisioned`, `token` or
`local`) and the token times, never the token.

## Turn it off

A secret that exists only in OpenBao is lost to KumoMTA when OpenBao is
turned off: DKIM signing of that domain stops (messages leave unsigned,
`key_location` becomes `missing`) and the smarthost password or webhook
token stop working until they are set again.

1. `list-openbao-only-secrets` (reader) lists those secrets: kind, name
   and OpenBao path, plus whether the current token can read each one. It
   never returns the values.

   ```
   api-cli run module/kumomta1/list-openbao-only-secrets
   {"vault_enabled": true, "copyable": true, "items": [
     {"kind": "dkim_key", "name": "kumo1._domainkey.example.org",
      "domain": "example.org", "selector": "kumo1",
      "path": "kumomta/dkim/example.org/kumo1", "readable": true},
     {"kind": "smarthost_password", "name": "smarthost_password",
      "path": "kumomta/smarthost", "readable": true}]}
   ```

2. `copy-openbao-to-local` (admin) reads them with the current token and
   writes the local 0600 files. A DKIM key is copied only when it matches
   the published public key. The output lists the copied and the failed
   items, without values; the action fails if any item failed.

3. `configure-module` with `"vault_enabled": false`. If secrets still
   exist only in OpenBao, the action goes on and returns a warning:

   ```
   {"warnings": [{"id": "openbao_items_unavailable",
                  "items": ["kumo1._domainkey.example.org"]}]}
   ```

The OpenBao page does this for you: when OpenBao was on and you turn it
off, it shows the list in a warning and offers "Copy to local storage and
turn off" (when the token can read every item) or "Turn off anyway".

## Discovery

[geniusdynamics/ns8-openbao](https://github.com/geniusdynamics/ns8-openbao)
publishes `module/<id>/srv/http/openbao` when its "Cluster network API"
setting is on. `list-openbao-servers` returns those instances in
`servers` (the UI choice "OpenBao of this cluster" sets `VAULT_ADDR` to
one of them) and the other openbao instances of the cluster in
`unpublished`: the UI names them with the setting to turn on. "Other
OpenBao or Vault" takes any URL.

## See also

- [security.md](security.md): credential lifecycle and hardening
- [dependencies.md](dependencies.md#openbao): what happens while OpenBao is
  down or sealed
