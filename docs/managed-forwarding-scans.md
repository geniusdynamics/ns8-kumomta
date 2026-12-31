# Scan forwarded mail with a managed Rspamd instance

This opt-in setting protects native forwarding rules, including catch-all
rules and masked addresses, masked replies and SRS returns. A transaction
with any protected recipient is scanned once with the original message and
envelope recipients, before KumoMTA creates forwarding copies, counts rule
hits, creates reverse aliases or rewrites addresses. A refusal applies to
the entire SMTP transaction, including other recipients in it.

The existing external Rspamd URL, password and submission guardrails remain
independent. Ordinary relay and store-only transactions keep their
previous policy. If both inbound options are enabled, managed scanning
takes precedence for protected transactions; external scanning still
applies to other rule transactions as before.

## Set up a binding

1. Install and configure `ns8-rspamd`. Its scan-only `/checkv2` endpoint
   must have its own DNS name and a matching TLS SAN. DNS must resolve only
   to the provider node's NS8 WireGuard address. Use the provider's
   [operator guide](https://github.com/geniusdynamics/ns8-rspamd/blob/1.0.1/docs/operator.md).
2. For required antivirus, configure the ClamAV provider(s) and authorize
   Rspamd to use them. Enable required AV in Rspamd. KumoMTA never connects
   to ClamAV directly.
3. On a protected admin shell, obtain the Rspamd and KumoMTA instance UUIDs
   (`runagent -m rspamd1 printenv MODULE_UUID`, and the same for `kumomta1`).
   Generate a distinct token for each consumer/provider binding. Authorize
   the KumoMTA instance ID and UUID on Rspamd with the verifier only:

   ```bash
   umask 077
   openssl rand -base64 32 | tr '+/' '-_' | tr -d '=\n' > scanner.token
   sha256sum scanner.token
   ```

4. Place the original token in KumoMTA over stdin on its node. The CA file
   contains the operator's public CA bundle; use an empty file for system
   trust. Do not place the token in an NS8 task, URL or command argument.

   ```bash
   jq -n --arg uuid "$RSPAMD_UUID" --arg tls_name "$RSPAMD_TLS_NAME" \
     --rawfile token scanner.token --rawfile ca scanner-ca.pem \
     '{uuid:$uuid,tls_name:$tls_name,token:$token,ca:$ca}' |
     runagent -m kumomta1 kumomta-scanner bind
   ```

5. In **Forwarding**, choose managed spam scanning (`spam`) or spam and
   required antivirus (`antivirus`), choose the primary scanner and
   optionally an equivalent standby, and save. The CLI equivalent is:

   ```bash
   api-cli run module/kumomta1/configure-module --data \
     "$(jq -cn --arg uuid "$RSPAMD_UUID" \
       '{scanner_mode:"spam",scanner_providers:[$uuid],scanner_max_bytes:10485760}')"
   api-cli run module/kumomta1/list-scanner-providers --data '{}'
   api-cli run module/kumomta1/test-managed-scanner --data '{}'
   ```

   The test sends a synthetic message to each saved provider, independently
   of failover. `pass`, `reject` or `defer` mean the scanner returned a
   recognized verdict; the other results indicate a connection, contract
   or configuration problem.

Spam-only mode works with Rspamd 1.0.0 in `off` AV mode. Required
antivirus needs [ns8-rspamd 1.0.1](https://github.com/geniusdynamics/ns8-rspamd/releases/tag/1.0.1)
or later with ClamAV configured. That version supplies exactly one
`X-NS8-AV-Mode: required` header on a successful verdict after the same
request completed its mandatory AV check. Rspamd 1.0.0 does not provide
that proof, so KumoMTA defers in required mode with that version. A
discovery record advertising required AV is also necessary and does not
substitute for the per-message proof.

## Limits and recovery

- Set the local scan limit to a value both selected providers support
  (1 KiB to 10 MiB, 10 MiB by default). Mail exceeding the scan limit is
  deferred with `451`, without asking a provider to scan a partial body.
  Adjust limits or the sender's message size to resolve a persistent mismatch.
- Scanner rejection (spam or malware) gives `550`; greylisting, incomplete
  inspection, certificate or credential failure and any unrecognized result
  give `451`. The helper never follows redirects. A missing primary, transport
  interruption or scanner `429` can use one configured standby within the
  same eight-second budget. Spam-only mode can also use a standby on `503`.
  Required-AV mode defers on `503`: Rspamd uses that code for both temporary
  outages and incomplete antivirus inspection. Rspamd still manages
  failover between its own ClamAV providers. A protocol, size, trust or
  identity failure cannot use a standby to turn the failure into acceptance.
- Discovery is refreshed on provider change and periodically. The helper
  connects to the verified WireGuard address directly and verifies TLS
  against the approved name and that binding's CA. If a provider changes
  its TLS name, approve it again via the private binding command. If it
  changes UUID, authorize a new binding before selecting the replacement.
- Keep standby policy, limits and training equivalent. Rotate at the provider
  and update the token on the consumer; mail may temporarily defer during
  rotation. Revoke at the provider and use `runagent -m kumomta1
  kumomta-scanner unbind UUID` to remove a local credential.
- Backups include protected binding files and settings but no transient
  discovery cache. A binding works only for its original consumer UUID.
  If a restored instance gets a new UUID, or a clone is created, grant its
  new instance ID/UUID and provision a fresh token: the protection remains
  enabled and affected mail defers until the grant is usable. Provider
  restores may also require fresh grants.
