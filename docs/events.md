# Event streaming: NATS and Kafka

KumoMTA writes a log record for every reception, delivery attempt, bounce,
deferral, expiration, feedback report and rejection. Event streaming sends
these records to the message brokers of the cluster, so that other
applications react to them in real time or keep them for analytics:

| Mode | Sinks | Use |
|---|---|---|
| `off` (default) | none | the local log files only |
| `nimble` | ns8-nats (JetStream) | real-time triggers: suppress an address after a hard bounce, alert on a burst of deferrals, update a CRM |
| `ultimate` | ns8-nats and ns8-kafka | the triggers, plus the complete stream in a Kafka topic for long-term retention and analytics; ns8-kafka can archive the topic to ns8-seaweedfs |

The local disk logs (`/var/log/kumomta`, the Queue page, `list-recent-events`)
stay on in every mode: streaming adds sinks, it replaces nothing.

## Architecture

```
                 log records
   kumod ──┬──> local disk logs (always)
           │
           ├──> ns8_nats.log_hook  (spooled queue) ──JetStream publish──> ns8-nats
           │                                                        stream KUMOMTA_<ID>
           │                                                                 │
           │                                     bridged mode: Redpanda Connect bridge
           │                                     of ns8-kafka (nats_jetstream input)
           │                                                                 v
           └──> ns8_kafka.log_hook (spooled queue) ──produce (direct)──> ns8-kafka
                                                                     topic kumomta.logs
                                                                             │
                                                         archiver of ns8-kafka (optional)
                                                                             v
                                                       ns8-seaweedfs S3: <topic>/year=…/….jsonl.zst
```

- Each sink is a KumoMTA log hook (`policy-extras.log_hooks`) with its own
  queue, `ns8_nats.log_hook` and `ns8_kafka.log_hook`. A record is written
  to the spool before it is sent, exactly like a message.
- SeaweedFS never talks to KumoMTA: the archive of the Kafka topic is
  configured in ns8-kafka.
- Every broker connection uses the cluster VPN address of the provider
  (its service record): nothing goes through the public network.

The modules around the pipeline, the networks and the authorizations are in
[architecture.md](architecture.md); what happens when a broker, the bridge
or SeaweedFS is down, and how the backlogs are bounded, is in
[dependencies.md](dependencies.md).

## Configure

On the **Event streaming** page choose the mode and the instances, or:

```
api-cli run module/kumomta1/configure-module --data '{
  "events_mode": "nimble",
  "events_nats": "nats1",
  "events_nats_types": [],
  "events_nats_max_age_hours": 168
}'
```

```
api-cli run module/kumomta1/configure-module --data '{
  "events_mode": "ultimate",
  "events_nats": "nats1",
  "events_nats_types": ["Bounce", "TransientFailure", "Feedback", "Rejection"],
  "events_kafka": "kafka1",
  "events_kafka_mode": "bridged"
}'
```

| Setting | Default | Meaning |
|---|---|---|
| `events_mode` | `off` | `off`, `nimble` or `ultimate` |
| `events_nats` | | ns8-nats instance (`list-nats-modules`) |
| `events_nats_types` | `[]` | record types published to NATS. Empty: every type in `nimble`, `Bounce`, `TransientFailure`, `Feedback`, `Rejection` in `ultimate`. Ignored in `ultimate` + `bridged`: every type goes to NATS |
| `events_nats_max_age_hours` | `168` | retention of the JetStream stream |
| `events_kafka` | | ns8-kafka instance (`list-kafka-modules`), `ultimate` only |
| `events_kafka_mode` | `bridged` | `bridged` or `direct`, see below |
| `events_kafka_topic` | `kumomta.logs` | Kafka topic (`direct`) |
| `events_kafka_retention_hours` | `720` | retention of the topic (`direct`) |

Validation refuses an instance that does not publish its service record
(`nats_not_found`, `kafka_not_found`), `ultimate` without both instances,
and `direct` with a Kafka instance that offers no SASL mechanism KumoMTA
supports (`kafka_mechanism_unsupported`). An instance is looked up only
when it changes or a sink is turned on, so a restore or a clone does not
fail while the provider is away.

Changing the mode or the Kafka mode restarts kumod once (log hooks are
declared at startup); the spool keeps every queued message and record.
Record types, credentials and endpoints apply live, with a configuration
epoch bump.

## Subjects, stream and payload

| | NATS | Kafka |
|---|---|---|
| Destination | subject `kumomta.<module id>.<type in lower case>`, e.g. `kumomta.kumomta1.bounce` | topic `events_kafka_topic` |
| Retention | stream `KUMOMTA_<MODULE ID>`, e.g. `KUMOMTA_KUMOMTA1`, subjects `kumomta.kumomta1.>`, `events_nats_max_age_hours` | `events_kafka_retention_hours`, 3 partitions |
| Key / id | header `Nats-Msg-Id`: SHA-256 of the record (JetStream drops a retried record inside its duplicate window) | key: the KumoMTA message id (`id`), so every record of a message is in one partition, in order |
| Headers | `Kumo-Record-Type`, `Kumo-Message-Id` | `kumo-record-type` |
| Payload | the JSON log record | the JSON log record, lz4-compressed batches |

Types (`type`): `Reception`, `Delivery`, `Bounce`, `TransientFailure`,
`Expiration`, `AdminBounce`, `OOB`, `Feedback`, `Rejection`.

The payload is the KumoMTA log record, with the `Subject` and `Message-ID`
headers and the `tenant`, `campaign`, `extra`, `x_message_ref` and
`inbound_rule` metadata, the same fields as the [webhook](webhooks.md):

```json
{
  "type": "Bounce",
  "id": "1d98076abbbc11ef9d1f6c240859e3f4",
  "sender": "bounces@example.org",
  "recipient": "someone@example.net",
  "queue": "acme@example.net",
  "site": "(alt1|alt2|alt3|alt4)?.gmail-smtp-in.l.google.com:25",
  "size": 4211,
  "response": {"code": 550, "enhanced_code": {"class": 5, "subject": 1, "detail": 1},
               "content": "The email account that you tried to reach does not exist.",
               "command": "."},
  "peer_address": {"name": "gmail-smtp-in.l.google.com.", "addr": "142.250.102.27:25"},
  "timestamp": 1764950400,
  "created": 1764950398,
  "num_attempts": 0,
  "bounce_classification": "InvalidRecipient",
  "egress_pool": "default",
  "egress_source": "default",
  "meta": {"tenant": "acme", "campaign": "welcome", "x_message_ref": "order-4711"},
  "headers": {"Subject": "Welcome", "Message-ID": "<4711@example.org>"},
  "delivery_protocol": "ESMTP",
  "reception_protocol": "ESMTP",
  "nodeid": "b8a7c0d6-…"
}
```

## Direct or bridged (ultimate)

**Bridged** (default): kumod publishes every record to NATS only. The
bridge of ns8-kafka (Redpanda Connect, `nats_jetstream` input with its own
ns8-nats credentials) copies the stream to a Kafka topic. This module holds
no Kafka credentials and makes one publish per record. Configure the bridge
in ns8-kafka with the subjects `kumomta.<module id>.>` (stream
`KUMOMTA_<MODULE ID>`) and the topic of your choice, **after** turning
streaming on here: the first client that creates a stream owns it, and
only the owner can change its retention ([operations.md](operations.md#install-and-configure-order)).
One bridge reads one stream, so it serves one KumoMTA instance (use direct
mode for the others). `events_kafka_topic` and
`events_kafka_retention_hours` are not used in this mode. The NATS
stream must keep the records long enough for the bridge to catch up after
an outage of Kafka (`events_nats_max_age_hours`).

**Direct**: kumod also produces every record to Kafka with its own
credentials (`grant-client` of ns8-kafka: the topic is created with 3
partitions and the retention, the user gets WRITE on it). NATS still gets
the types of `events_nats_types`. Use it when NATS must keep only the
real-time types, or to avoid the bridge hop.

Limits of the KumoMTA image (2026.09.29): its librdkafka is built without
OpenSSL and libsasl2, so **SASL/PLAIN is its only SASL mechanism** (no
SCRAM, no TLS), and zstd is not compiled in (`lz4` is used). Direct mode
therefore needs an ns8-kafka instance whose client listener accepts
SASL/PLAIN for the granted users, advertised in its service record
(`sasl_mechanism` = `SCRAM-SHA-512,PLAIN`). ns8-kafka loads PLAIN users
only at start, so each `grant-client` and `revoke-client` restarts its
broker (about 15 seconds): turning direct mode on or off briefly interrupts
every Kafka client of that instance. Otherwise validation answers
`kafka_mechanism_unsupported`: use bridged mode, whose Redpanda Connect
bridge speaks SCRAM.

## Credentials

- The module gets its own client from the provider's `grant-client`
  action (roles `natsclient` of ns8-nats and `kafkaclient` of ns8-kafka,
  authorizations `nats@any:natsclient kafka@any:kafkaclient`). NATS input:
  `{"publish": ["kumomta.<id>.>"], "stream": {"name": "KUMOMTA_<ID>",
  "subjects": ["kumomta.<id>.>"], "max_age_hours": N, "max_bytes": 0}}`;
  Kafka input: `{"topics": [{"name": T, "partitions": 3,
  "retention_hours": N}], "produce": [T], "consume": [], "group_prefix": ""}`.
- Every grant rotates the password, so the module asks again only when
  needed: first use, another instance, other grant parameters (stream
  retention, topic), the provider record moved (`service-nats-changed`,
  `service-kafka-changed`, also `nats-changed` and `kafka-changed`), a
  clone or a restore (a new instance never reuses the client of its
  source), or a missing password.
- The password goes to a 0600 file under `state/secrets`
  (`events_nats_password`, `events_kafka_password`), or to OpenBao
  (`<path>/events_nats`, `<path>/events_kafka`) when OpenBao is the secret
  backend ([openbao.md](openbao.md)). Turning OpenBao off or changing its
  path grants new credentials. The password never appears in `init.lua`,
  the task output of the reader actions, or the logs; `state/events.json`
  keeps the user name, endpoints and the time of the grant.
- The old provider's `revoke-client` runs when the module switches to
  another instance, turns the sink off (or Kafka to bridged) and on
  `destroy-module`. The providers also drop the client on `module-removed`;
  when a provider is removed, this module forgets its credentials.
- A failed grant is a warning (`events_grant_failed`,
  `events_provider_not_found`, `events_kafka_mechanism_unsupported` in the
  `configure-module` output), never an error: mail keeps flowing, the
  records wait in the queue. Save the settings again, or let the next
  `service-*-changed` event of the provider retry.

## Delivery guarantees and back-pressure

- **At least once.** A record leaves the queue only when the broker
  acknowledged it: the JetStream publish ack (`await_ack`), the Kafka
  delivery report of every record of the batch. Any error is a transient
  failure (4xx): the record is retried after 1 minute, then with back-off
  up to 5 minutes, for up to **3 days**, then it expires (it is still in
  the local logs). Kafka batches of up to 100 records are retried as a
  whole, so a consumer may see a record twice: deduplicate on
  `id` + `type` + `timestamp` + `recipient`. On NATS, JetStream drops a
  retry it already stored within its duplicate window (2 minutes by
  default).
- **Outages never block mail.** The hook queues are separate from the mail
  queues; while a broker is down its records accumulate in the spool
  (`queued` on the status card) and drain when it is back. Budget the
  spool for the record rate of your traffic times the outage you want to
  ride out (roughly 1 KB per record).
- **Back-pressure** inside kumod: at most 128000 records wait in memory
  for the hook (`back_pressure` of `kumo.configure_log_hook`); beyond that
  the logging of new records waits for the spool, which slows the
  processing of mail instead of losing records. This only happens when the
  disk cannot keep up, not when a broker is down.
- One broker connection per KumoMTA Lua context, reused by its queue
  connections; a new grant or a configuration epoch bump replaces it without
  a restart. The NATS connection is attempted in the `init` event, so a
  wrong endpoint or credential shows in the kumod log at startup (never
  fatal); the Kafka producer is built when the first batch is sent.
- Order: NATS keeps the publish order per subject only within one
  connection; Kafka keeps the order of the records of one message (same
  key, idempotent producer).

## Status

- **Event streaming** page: credentials of each sink (instance, servers,
  stream or topic, time of the grant, last error) and its queue: records
  waiting, published, deferred attempts, expired.
- `get-configuration` → `events_status` (no secrets), `get-queue-status` →
  `event_sinks`:

  ```json
  {"sink": "nats", "queue": "ns8_nats.log_hook", "enabled": true,
   "queued": 0, "scheduled": 0, "published": 1520, "deferred": 3, "failed": 0}
  ```

- Prometheus (`/metrics`): `queued_count_by_provider{provider="ns8_nats.log_hook"}`,
  `total_messages_delivered_by_provider`, `total_messages_transfail_by_provider`.

## Sample consumers

Consumers use their own credentials (a user of ns8-nats or ns8-kafka with
subscribe or consume rights), never those of this module. The commands
assume the endpoint of the provider's service record, here
`10.5.4.1:20001` (NATS) and `10.5.4.2:20002` (Kafka).

NATS, with the [nats CLI](https://github.com/nats-io/natscli):

```
# Live tail of the bounces and complaints of kumomta1
nats --server nats://10.5.4.1:20001 --user app --password '…' \
  sub 'kumomta.kumomta1.bounce' 'kumomta.kumomta1.feedback'

# The stream and a durable pull consumer that survives restarts
nats --server nats://10.5.4.1:20001 --user app --password '…' stream info KUMOMTA_KUMOMTA1
nats --server nats://10.5.4.1:20001 --user app --password '…' consumer add KUMOMTA_KUMOMTA1 suppression \
  --pull --deliver all --ack explicit --filter 'kumomta.kumomta1.bounce' --defaults
nats --server nats://10.5.4.1:20001 --user app --password '…' consumer next KUMOMTA_KUMOMTA1 suppression --count 10
```

Kafka, with [kcat](https://github.com/edenhill/kcat):

```
kcat -b 10.5.4.2:20002 -X security.protocol=SASL_PLAINTEXT \
  -X sasl.mechanisms=SCRAM-SHA-512 -X sasl.username=analytics -X sasl.password='…' \
  -C -G analytics-reader kumomta.logs -f 'partition %p offset %o key %k\n%s\n'

# Hard bounces of the last records, with jq
kcat -b 10.5.4.2:20002 -X security.protocol=SASL_PLAINTEXT -X sasl.mechanisms=SCRAM-SHA-512 \
  -X sasl.username=analytics -X sasl.password='…' -C -t kumomta.logs -o -1000 -e \
  | jq -c 'select(.type == "Bounce") | {recipient, code: .response.code, class: .bounce_classification}'
```

## Upgrade

`update-module.d/06events` writes the event settings with `events_mode`
`off` on an existing install: nothing changes until streaming is turned on.
The new authorizations (`nats@any:natsclient`, `kafka@any:kafkaclient`)
come with the image labels.
