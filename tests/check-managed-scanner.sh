#!/bin/bash
# Runs only in the disposable NS8 test guest, as its administrator.
set -Eeuo pipefail
trap 'echo "Scanner fixture failed at line $LINENO" >&2' ERR
umask 077

module=$1
uuid=$2
fixture=$3
provider=rspamd999999
name=rspamd-scanner.ns8-ci.test
key="module/$provider/srv/tcp/rspamd-scan"
work=$(mktemp -d)
pid=
redis() { runagent redis-exec "$@"; }
cleanup() {
    if [ -n "$pid" ]; then
        kill "$pid" 2>/dev/null || :
        wait "$pid" 2>/dev/null || :
    fi
    redis DEL "$key" >/dev/null
    redis HDEL cluster/module_uuid "$provider" >/dev/null
    redis HDEL cluster/module_node "$provider" >/dev/null
    sed -i '/# ns8-kumomta-scanner-fixture$/d' /etc/hosts
    rm -f "$work"/ca.pem "$work"/key.pem "$work"/token "$work"/port
    rmdir "$work"
}

[[ $(redis-cli --raw HEXISTS cluster/module_node "$provider") == 0 ]]
[[ $(redis-cli --raw HEXISTS cluster/module_uuid "$provider") == 0 ]]
[[ $(redis-cli --raw EXISTS "$key") == 0 ]]
trap cleanup EXIT

mesh=$(redis HGET node/1/vpn ip_address)
printf '%s %s %s. # ns8-kumomta-scanner-fixture\n' "$mesh" "$name" "$name" >> /etc/hosts
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1 \
    -subj "/CN=$name" -addext "subjectAltName=DNS:$name" \
    -out "$work/ca.pem" -keyout "$work/key.pem" 2>/dev/null
openssl rand -base64 32 | tr '+/' '-_' | tr -d '=\n' > "$work/token"
python3 "$fixture" "$mesh" "$work" &
pid=$!
for _ in {1..50}; do
    [[ -s "$work/port" ]] && break
    sleep 0.1
done
port=$(cat "$work/port")

redis HSET cluster/module_node "$provider" 1 >/dev/null
redis HSET cluster/module_uuid "$provider" "$uuid" >/dev/null
redis HSET "$key" host "$mesh" node 1 module_uuid "$uuid" port "$port" \
    tls_name "$name" scheme https version 1 path /checkv2 auth password-header \
    max_bytes 10485760 av_mode required >/dev/null
jq -n --arg uuid "$uuid" --arg tls_name "$name" \
    --rawfile ca "$work/ca.pem" --rawfile token "$work/token" \
    '{uuid:$uuid,tls_name:$tls_name,token:$token,ca:$ca}' |
    runagent -m "$module" kumomta-scanner bind

action() { api-cli run "module/$module/$1" --data "${2:-"{}"}"; }
refresh() { runagent -m "$module" systemctl --user start kumomta-scanner-discovery.service; }
action configure-module "{\"scanner_mode\":\"antivirus\",\"scanner_providers\":[\"$uuid\"]}"
refresh
action list-scanner-providers |
    jq -e --arg uuid "$uuid" '.providers[] | select(.uuid == $uuid and .state == "available" and .credential_set and .av_mode == "required")'
action test-managed-scanner |
    jq -e --arg uuid "$uuid" '.providers == [{uuid:$uuid,state:"pass"}]'

redis HSET "$key" av_mode off >/dev/null
redis PUBLISH "module/$provider/event/service-rspamd-scan-changed" \
    "{\"module_id\":\"$provider\",\"module_uuid\":\"$uuid\",\"key\":\"$key\"}" >/dev/null
for _ in {1..35}; do
    result=$(action test-managed-scanner)
    if jq -e --arg uuid "$uuid" '.providers == [{uuid:$uuid,state:"av_mode"}]' <<< "$result"; then
        break
    fi
    sleep 1
done
jq -e --arg uuid "$uuid" '.providers == [{uuid:$uuid,state:"av_mode"}]' <<< "$result"

# Keep the saved policy and private token for the subsequent restore test.
# The fixture goes away; refresh must immediately reject that dependency.
redis DEL "$key" >/dev/null
refresh
action test-managed-scanner |
    jq -e --arg uuid "$uuid" '.providers == [{uuid:$uuid,state:"unavailable"}]'
