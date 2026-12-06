<!--
  Copyright (C) 2026 Genius Dynamics
  SPDX-License-Identifier: GPL-3.0-or-later
-->
<template>
  <cv-grid fullWidth>
    <cv-row>
      <cv-column class="page-title">
        <h2>{{ $t("events.title") }}</h2>
      </cv-column>
    </cv-row>
    <cv-row v-if="error.getConfiguration">
      <cv-column>
        <NsInlineNotification
          kind="error"
          :title="$t('action.get-configuration')"
          :description="error.getConfiguration"
          :showCloseButton="false"
        />
      </cv-column>
    </cv-row>
    <!-- settings -->
    <cv-row>
      <cv-column>
        <cv-tile light>
          <p class="mg-bottom maxwidth">{{ $t("events.description") }}</p>
          <cv-form @submit.prevent="save">
            <cv-radio-group
              :legend="$t('events.mode')"
              vertical
              class="mg-bottom"
              ref="events_mode"
            >
              <cv-radio-button
                :label="$t('events.mode_off')"
                value="off"
                v-model="events_mode"
                :disabled="busy"
              />
              <p class="radio-description">
                {{ $t("events.mode_off_description") }}
              </p>
              <cv-radio-button
                :label="$t('events.mode_nimble')"
                value="nimble"
                v-model="events_mode"
                :disabled="busy"
              />
              <p class="radio-description">
                {{ $t("events.mode_nimble_description") }}
              </p>
              <cv-radio-button
                :label="$t('events.mode_ultimate')"
                value="ultimate"
                v-model="events_mode"
                :disabled="busy"
              />
              <p class="radio-description">
                {{ $t("events.mode_ultimate_description") }}
              </p>
            </cv-radio-group>
            <NsInlineNotification
              v-if="error.events_mode"
              kind="error"
              :title="error.events_mode"
              :showCloseButton="false"
              class="maxwidth"
            />

            <!-- NATS -->
            <template v-if="events_mode !== 'off'">
              <h5 class="mg-bottom-sm">{{ $t("events.nats") }}</h5>
              <p class="mg-bottom helper maxwidth">
                {{ $t("events.nats_description") }}
              </p>
              <cv-select
                :label="$t('events.nats_instance')"
                v-model="events_nats"
                :helper-text="$t('events.nats_instance_helper')"
                :invalid-message="error.events_nats"
                :disabled="busy || loading.listNats"
                ref="events_nats"
                class="mg-bottom maxwidth"
              >
                <cv-select-option value="">{{
                  $t("events.choose_instance")
                }}</cv-select-option>
                <cv-select-option
                  v-for="mod in natsOptions"
                  :key="mod.module_id"
                  :value="mod.module_id"
                  >{{ mod.label }}</cv-select-option
                >
              </cv-select>
              <NsInlineNotification
                v-if="error.listNats"
                kind="warning"
                :title="$t('action.list-nats-modules')"
                :description="error.listNats"
                :showCloseButton="false"
                class="maxwidth"
              />
              <NsInlineNotification
                v-else-if="!loading.listNats && !natsModules.length"
                kind="info"
                :title="$t('events.no_nats')"
                :description="$t('events.no_nats_description')"
                :showCloseButton="false"
                class="maxwidth"
              />
              <template v-if="!allTypesForced">
                <div class="label">{{ $t("events.nats_types") }}</div>
                <div class="checkboxes">
                  <NsCheckbox
                    v-for="rtype in recordTypes"
                    :key="rtype"
                    :label="rtype"
                    :value="rtype"
                    v-model="events_nats_types"
                    :disabled="busy"
                  />
                </div>
                <p class="helper mg-bottom maxwidth">
                  {{
                    events_mode === "ultimate"
                      ? $t("events.nats_types_helper_ultimate")
                      : $t("events.nats_types_helper_nimble")
                  }}
                </p>
              </template>
              <p v-else class="helper mg-bottom maxwidth">
                {{ $t("events.nats_types_bridged") }}
              </p>
              <NsTextInput
                type="number"
                :label="$t('events.nats_max_age_hours')"
                v-model.number="events_nats_max_age_hours"
                :helper-text="$t('events.nats_max_age_hours_helper')"
                :invalid-message="error.events_nats_max_age_hours"
                :disabled="busy"
                ref="events_nats_max_age_hours"
                class="mg-bottom narrow"
              />
            </template>

            <!-- Kafka -->
            <template v-if="events_mode === 'ultimate'">
              <h5 class="mg-bottom-sm">{{ $t("events.kafka") }}</h5>
              <p class="mg-bottom helper maxwidth">
                {{ $t("events.kafka_description") }}
              </p>
              <cv-select
                :label="$t('events.kafka_instance')"
                v-model="events_kafka"
                :invalid-message="error.events_kafka"
                :disabled="busy || loading.listKafka"
                ref="events_kafka"
                class="mg-bottom maxwidth"
              >
                <cv-select-option value="">{{
                  $t("events.choose_instance")
                }}</cv-select-option>
                <cv-select-option
                  v-for="mod in kafkaOptions"
                  :key="mod.module_id"
                  :value="mod.module_id"
                  >{{ mod.label }}</cv-select-option
                >
              </cv-select>
              <NsInlineNotification
                v-if="error.listKafka"
                kind="warning"
                :title="$t('action.list-kafka-modules')"
                :description="error.listKafka"
                :showCloseButton="false"
                class="maxwidth"
              />
              <NsInlineNotification
                v-else-if="!loading.listKafka && !kafkaModules.length"
                kind="info"
                :title="$t('events.no_kafka')"
                :description="$t('events.no_kafka_description')"
                :showCloseButton="false"
                class="maxwidth"
              />
              <cv-radio-group
                :legend="$t('events.kafka_mode')"
                vertical
                class="mg-bottom"
                ref="events_kafka_mode"
              >
                <cv-radio-button
                  :label="$t('events.kafka_mode_bridged')"
                  value="bridged"
                  v-model="events_kafka_mode"
                  :disabled="busy"
                />
                <p class="radio-description">
                  {{ $t("events.kafka_mode_bridged_description") }}
                </p>
                <cv-radio-button
                  :label="$t('events.kafka_mode_direct')"
                  value="direct"
                  v-model="events_kafka_mode"
                  :disabled="busy"
                />
                <p class="radio-description">
                  {{ $t("events.kafka_mode_direct_description") }}
                </p>
              </cv-radio-group>
              <NsInlineNotification
                v-if="error.events_kafka_mode"
                kind="error"
                :title="error.events_kafka_mode"
                :showCloseButton="false"
                class="maxwidth"
              />
              <template v-if="events_kafka_mode === 'direct'">
                <NsTextInput
                  :label="$t('events.kafka_topic')"
                  v-model.trim="events_kafka_topic"
                  placeholder="kumomta.logs"
                  :invalid-message="error.events_kafka_topic"
                  :disabled="busy"
                  ref="events_kafka_topic"
                  class="mg-bottom maxwidth"
                />
                <NsTextInput
                  type="number"
                  :label="$t('events.kafka_retention_hours')"
                  v-model.number="events_kafka_retention_hours"
                  :helper-text="$t('events.kafka_retention_hours_helper')"
                  :invalid-message="error.events_kafka_retention_hours"
                  :disabled="busy"
                  ref="events_kafka_retention_hours"
                  class="mg-bottom narrow"
                />
              </template>
              <NsInlineNotification
                v-else
                kind="info"
                :title="$t('events.bridge_title')"
                :description="
                  $t('events.bridge_description', {
                    subjects: subjectPrefix + '.>',
                    stream: streamName,
                  })
                "
                :showCloseButton="false"
                class="maxwidth"
              />
              <NsInlineNotification
                kind="info"
                :title="$t('events.archive_title')"
                :description="$t('events.archive_description')"
                :showCloseButton="false"
                class="maxwidth"
              />
            </template>

            <NsInlineNotification
              v-if="error.configureModule"
              kind="error"
              :title="$t('action.configure-module')"
              :description="error.configureModule"
              :showCloseButton="false"
            />
            <NsButton
              kind="primary"
              :icon="Save20"
              :loading="loading.configureModule"
              :disabled="busy"
              >{{ $t("common.save") }}</NsButton
            >
          </cv-form>
        </cv-tile>
      </cv-column>
    </cv-row>

    <!-- status of the sinks -->
    <cv-row v-if="activeSinks.length">
      <cv-column>
        <cv-tile light>
          <div class="toolbar">
            <h4>{{ $t("events.status") }}</h4>
            <NsButton
              kind="ghost"
              :icon="Restart20"
              :disabled="loading.queue || loading.getConfiguration"
              @click="refresh"
              >{{ $t("queue.refresh") }}</NsButton
            >
          </div>
          <NsInlineNotification
            v-if="error.queue"
            kind="warning"
            :title="$t('action.get-queue-status')"
            :description="error.queue"
            :showCloseButton="false"
          />
          <div class="sinks">
            <div v-for="sink in activeSinks" :key="sink.key" class="sink">
              <h5 class="mg-bottom-sm">
                {{ $t("events.sink_" + sink.key) }}
                <NsTag
                  size="sm"
                  :kind="sink.status.ready ? 'green' : 'red'"
                  :label="
                    sink.status.ready
                      ? $t('events.credentials_ready')
                      : $t('events.credentials_missing')
                  "
                />
              </h5>
              <dl class="facts">
                <dt>{{ $t("events.instance") }}</dt>
                <dd>{{ sink.status.module_id || "-" }}</dd>
                <template v-if="sink.key === 'nats'">
                  <dt>{{ $t("events.servers") }}</dt>
                  <dd>{{ (sink.status.servers || []).join(", ") || "-" }}</dd>
                  <dt>{{ $t("events.stream") }}</dt>
                  <dd>{{ sink.status.stream || streamName }}</dd>
                  <dt>{{ $t("events.subjects") }}</dt>
                  <dd>{{ subjectsText(sink.status) }}</dd>
                  <dt>{{ $t("events.types") }}</dt>
                  <dd>
                    {{
                      (sink.status.types || []).length
                        ? sink.status.types.join(", ")
                        : $t("events.all_types")
                    }}
                  </dd>
                </template>
                <template v-else>
                  <dt>{{ $t("events.bootstrap_servers") }}</dt>
                  <dd>
                    {{
                      (sink.status.bootstrap_servers || []).join(", ") || "-"
                    }}
                  </dd>
                  <dt>{{ $t("events.topic") }}</dt>
                  <dd>{{ sink.status.topic || events_kafka_topic }}</dd>
                  <dt>{{ $t("events.mechanism") }}</dt>
                  <dd>{{ sink.status.mechanism || "-" }}</dd>
                </template>
                <dt>{{ $t("events.granted_at") }}</dt>
                <dd>{{ sink.status.granted_at || "-" }}</dd>
                <template v-if="sink.queue">
                  <dt>{{ $t("events.waiting") }}</dt>
                  <dd>{{ sink.queue.queued }}</dd>
                  <dt>{{ $t("events.published") }}</dt>
                  <dd>{{ sink.queue.published }}</dd>
                  <dt>{{ $t("events.deferred") }}</dt>
                  <dd>{{ sink.queue.deferred }}</dd>
                  <dt>{{ $t("events.expired") }}</dt>
                  <dd>{{ sink.queue.failed }}</dd>
                </template>
              </dl>
              <NsInlineNotification
                v-if="sink.status.error"
                kind="warning"
                :title="$t('events.error_' + sink.status.error)"
                :description="$t('events.error_description')"
                :showCloseButton="false"
              />
            </div>
          </div>
          <p class="helper">{{ $t("events.status_helper") }}</p>
        </cv-tile>
      </cv-column>
    </cv-row>
  </cv-grid>
</template>

<script>
import { mapState } from "vuex";
import {
  QueryParamService,
  UtilService,
  TaskService,
  IconService,
  PageTitleService,
} from "@nethserver/ns8-ui-lib";
import ModuleTask from "@/mixins/moduleTask";

export default {
  name: "EventStreaming",
  mixins: [
    TaskService,
    IconService,
    UtilService,
    QueryParamService,
    PageTitleService,
    ModuleTask,
  ],
  pageTitle() {
    return this.$t("events.title") + " - " + this.appName;
  },
  data() {
    return {
      q: { page: "events" },
      urlCheckInterval: null,
      events_mode: "off",
      events_nats: "",
      events_nats_types: [],
      events_nats_max_age_hours: 168,
      events_kafka: "",
      events_kafka_mode: "bridged",
      events_kafka_topic: "kumomta.logs",
      events_kafka_retention_hours: 720,
      recordTypes: [
        "Reception",
        "Delivery",
        "Bounce",
        "TransientFailure",
        "Expiration",
        "AdminBounce",
        "OOB",
        "Feedback",
        "Rejection",
      ],
      eventsStatus: {},
      queueSinks: [],
      natsModules: [],
      kafkaModules: [],
      loading: {
        getConfiguration: false,
        configureModule: false,
        listNats: false,
        listKafka: false,
        queue: false,
      },
      error: {
        getConfiguration: "",
        configureModule: "",
        listNats: "",
        listKafka: "",
        queue: "",
        events_mode: "",
        events_nats: "",
        events_nats_types: "",
        events_nats_max_age_hours: "",
        events_kafka: "",
        events_kafka_mode: "",
        events_kafka_topic: "",
        events_kafka_retention_hours: "",
      },
    };
  },
  computed: {
    ...mapState(["instanceName", "core", "appName"]),
    busy() {
      return this.loading.getConfiguration || this.loading.configureModule;
    },
    allTypesForced() {
      return (
        this.events_mode === "ultimate" && this.events_kafka_mode === "bridged"
      );
    },
    subjectPrefix() {
      return "kumomta." + this.instanceName;
    },
    streamName() {
      return (
        "KUMOMTA_" +
        (this.instanceName || "").toUpperCase().replace(/[^A-Z0-9_]/g, "_")
      );
    },
    natsOptions() {
      return this.instanceOptions(this.natsModules, this.events_nats);
    },
    kafkaOptions() {
      return this.instanceOptions(this.kafkaModules, this.events_kafka);
    },
    activeSinks() {
      const sinks = [];
      for (const key of ["nats", "kafka"]) {
        const status = this.eventsStatus[key];
        if (status && status.enabled) {
          sinks.push({
            key,
            status,
            queue: this.queueSinks.find((q) => q.sink === key),
          });
        }
      }
      return sinks;
    },
  },
  created() {
    this.getConfiguration();
    this.listInstances();
    this.getQueueStatus();
  },
  beforeRouteEnter(to, from, next) {
    next((vm) => {
      vm.watchQueryData(vm);
      vm.urlCheckInterval = vm.initUrlBindingForApp(vm, vm.q.page);
    });
  },
  beforeRouteLeave(to, from, next) {
    clearInterval(this.urlCheckInterval);
    next();
  },
  methods: {
    subjectsText(status) {
      return (status.subject_prefix || this.subjectPrefix) + ".{type}";
    },
    instanceOptions(modules, current) {
      const options = modules.map((m) => ({
        module_id: m.module_id,
        label:
          (m.ui_name ? `${m.ui_name} (${m.module_id})` : m.module_id) +
          (m.node ? " - " + this.$t("events.node", { node: m.node }) : ""),
      }));
      // keep a configured instance visible even if it is gone
      if (current && !options.find((o) => o.module_id === current)) {
        options.push({
          module_id: current,
          label: this.$t("events.instance_not_found", { module: current }),
        });
      }
      return options;
    },
    async getConfiguration() {
      this.loading.getConfiguration = true;
      this.error.getConfiguration = "";
      try {
        const c = await this.runModuleTask("get-configuration");
        this.events_mode = c.events_mode || "off";
        this.events_nats = c.events_nats || "";
        this.events_nats_types = c.events_nats_types || [];
        this.events_nats_max_age_hours = c.events_nats_max_age_hours || 168;
        this.events_kafka = c.events_kafka || "";
        this.events_kafka_mode = c.events_kafka_mode || "bridged";
        this.events_kafka_topic = c.events_kafka_topic || "kumomta.logs";
        this.events_kafka_retention_hours =
          c.events_kafka_retention_hours || 720;
        if (Array.isArray(c.events_record_types)) {
          this.recordTypes = c.events_record_types;
        }
        this.eventsStatus = c.events_status || {};
      } catch (failure) {
        this.error.getConfiguration = this.taskErrorMessage(failure);
      }
      this.loading.getConfiguration = false;
    },
    async listInstances() {
      for (const [service, key, errorKey] of [
        ["nats", "natsModules", "listNats"],
        ["kafka", "kafkaModules", "listKafka"],
      ]) {
        this.loading[errorKey] = true;
        this.error[errorKey] = "";
        try {
          const out = await this.runModuleTask(`list-${service}-modules`);
          this[key] = out.modules || [];
        } catch (failure) {
          this.error[errorKey] = this.taskErrorMessage(failure);
        }
        this.loading[errorKey] = false;
      }
    },
    async getQueueStatus() {
      this.loading.queue = true;
      this.error.queue = "";
      try {
        const out = await this.runModuleTask("get-queue-status");
        this.queueSinks = out.event_sinks || [];
      } catch (failure) {
        this.error.queue = this.taskErrorMessage(failure);
      }
      this.loading.queue = false;
    },
    refresh() {
      this.getConfiguration();
      this.getQueueStatus();
    },
    validate() {
      this.clearErrors(this);
      if (this.events_mode === "off") {
        return true;
      }
      if (!this.events_nats) {
        this.error.events_nats = this.$t("events.instance_required");
        this.focusElement("events_nats");
        return false;
      }
      const hours = [
        ["events_nats_max_age_hours", this.events_nats_max_age_hours],
      ];
      if (this.events_mode === "ultimate") {
        if (!this.events_kafka) {
          this.error.events_kafka = this.$t("events.instance_required");
          this.focusElement("events_kafka");
          return false;
        }
        if (this.events_kafka_mode === "direct") {
          if (!/^[A-Za-z0-9._-]{1,249}$/.test(this.events_kafka_topic)) {
            this.error.events_kafka_topic = this.$t("validation.invalid_topic");
            this.focusElement("events_kafka_topic");
            return false;
          }
          hours.push([
            "events_kafka_retention_hours",
            this.events_kafka_retention_hours,
          ]);
        }
      }
      for (const [field, value] of hours) {
        const n = parseInt(value, 10);
        if (isNaN(n) || n < 1 || n > 87600) {
          this.error[field] = this.$t("validation.invalid_hours");
          this.focusElement(field);
          return false;
        }
      }
      return true;
    },
    async save() {
      if (!this.validate()) {
        return;
      }
      this.loading.configureModule = true;
      // configure-module merges: the settings of the other pages are kept
      const data = {
        events_mode: this.events_mode,
        events_nats: this.events_nats,
        events_nats_types: this.events_nats_types,
        events_nats_max_age_hours: parseInt(this.events_nats_max_age_hours, 10),
        events_kafka: this.events_kafka,
        events_kafka_mode: this.events_kafka_mode,
        events_kafka_topic: this.events_kafka_topic || "kumomta.logs",
        events_kafka_retention_hours: parseInt(
          this.events_kafka_retention_hours,
          10
        ),
      };
      try {
        await this.runModuleTask("configure-module", data, {
          title: this.$t("events.saving"),
          hidden: false,
        });
        this.refresh();
      } catch (failure) {
        this.error.configureModule = this.taskErrorMessage(failure);
      }
      this.loading.configureModule = false;
    },
  },
};
</script>

<style scoped lang="scss">
@import "../styles/carbon-utils";
.mg-bottom {
  margin-bottom: $spacing-06;
}
.mg-bottom-sm {
  margin-bottom: $spacing-03;
}
.maxwidth {
  max-width: 38rem;
}
.narrow {
  max-width: 16rem;
}
.helper {
  color: $text-02;
  font-size: 0.875rem;
}
.label {
  font-size: 0.75rem;
  margin-bottom: $spacing-03;
}
.checkboxes {
  display: flex;
  flex-wrap: wrap;
  gap: $spacing-05;
  margin-bottom: $spacing-03;
}
.radio-description {
  margin: 0 0 $spacing-04 $spacing-07;
  color: $text-02;
  font-size: 0.875rem;
}
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: $spacing-05;
}
.sinks {
  display: flex;
  flex-wrap: wrap;
  gap: $spacing-07;
  margin-bottom: $spacing-05;
}
.sink {
  flex: 1 1 22rem;
  max-width: 38rem;
}
.facts {
  display: grid;
  grid-template-columns: max-content 1fr;
  gap: $spacing-02 $spacing-05;
  margin-bottom: $spacing-05;
  word-break: break-word;
}
.facts dt {
  color: $text-02;
}
</style>
