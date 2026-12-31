<!--
  Copyright (C) 2026 Genius Dynamics
  SPDX-License-Identifier: GPL-3.0-or-later
-->
<template>
  <cv-grid fullWidth>
    <cv-row>
      <cv-column class="page-title">
        <h2>{{ $t("forwarding.title") }}</h2>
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
    <!-- counters -->
    <cv-row>
      <cv-column
        v-for="counter in counters"
        :key="counter.key"
        :md="4"
        :max="4"
      >
        <NsInfoCard
          light
          :title="String(summary[counter.key] || 0)"
          :description="$t('forwarding.summary_' + counter.key)"
          :icon="counter.icon"
          :loading="loading.getConfiguration"
          class="min-height-card"
        />
      </cv-column>
    </cv-row>
    <cv-row>
      <cv-column>
        <cv-tile light>
          <cv-form @submit.prevent="save">
            <h4 class="mg-bottom">{{ $t("forwarding.forwarding") }}</h4>
            <p class="mg-bottom maxwidth">
              {{ $t("forwarding.description") }}
            </p>
            <cv-skeleton-text
              v-if="loading.getConfiguration"
              :paragraph="true"
              :line-count="6"
            />
            <template v-else>
              <NsTextInput
                :label="$t('forwarding.srs_domain')"
                placeholder="fwd.example.org"
                v-model.trim="srs_domain"
                :helper-text="$t('forwarding.srs_domain_helper')"
                :invalid-message="error.srs_domain"
                :disabled="busy"
                ref="srs_domain"
                class="mg-bottom maxwidth"
              />
              <NsInlineNotification
                v-if="!srs_domain"
                kind="info"
                :title="$t('forwarding.forwarding_off')"
                :description="$t('forwarding.forwarding_off_description')"
                :showCloseButton="false"
                class="maxwidth"
              />
              <cv-select
                :label="$t('forwarding.forward_arc_domain')"
                v-model="forward_arc_domain"
                :helper-text="$t('forwarding.forward_arc_domain_helper')"
                :invalid-message="error.forward_arc_domain"
                :disabled="busy"
                ref="forward_arc_domain"
                class="mg-bottom maxwidth"
              >
                <cv-select-option value="">{{
                  $t("forwarding.no_arc_seal")
                }}</cv-select-option>
                <cv-select-option
                  v-for="dom in sendingDomains"
                  :key="dom"
                  :value="dom"
                  >{{ dom }}</cv-select-option
                >
              </cv-select>
              <NsTextInput
                type="number"
                min="5"
                max="100"
                :label="$t('forwarding.forward_max_received')"
                v-model.number="forward_max_received"
                :helper-text="$t('forwarding.forward_max_received_helper')"
                :invalid-message="error.forward_max_received"
                :disabled="busy"
                ref="forward_max_received"
                class="mg-bottom narrow"
              />

              <h4 class="mg-bottom">{{ $t("forwarding.masked") }}</h4>
              <cv-select
                :label="$t('forwarding.reply_domain')"
                v-model="reply_domain"
                :helper-text="$t('forwarding.reply_domain_helper')"
                :invalid-message="error.reply_domain"
                :disabled="busy"
                ref="reply_domain"
                class="mg-bottom maxwidth"
              >
                <cv-select-option value="">{{
                  $t("forwarding.reply_through_off")
                }}</cv-select-option>
                <cv-select-option
                  v-for="dom in sendingDomains"
                  :key="dom"
                  :value="dom"
                  >{{ dom }}</cv-select-option
                >
              </cv-select>

              <h4 class="mg-bottom">{{ $t("forwarding.managed_scanner") }}</h4>
              <cv-select
                v-model="scanner_mode"
                :label="$t('forwarding.scanner_mode')"
                :helper-text="$t('forwarding.scanner_mode_helper')"
                :disabled="busy"
                class="mg-bottom maxwidth"
              >
                <cv-select-option
                  v-for="mode in ['disabled', 'spam', 'antivirus']"
                  :key="mode"
                  :value="mode"
                  >{{ $t("forwarding.scanner_mode_" + mode) }}</cv-select-option
                >
              </cv-select>
              <template v-if="scanner_mode !== 'disabled'">
                <NsInlineNotification
                  v-if="scanner_mode === 'antivirus'"
                  kind="info"
                  :title="$t('forwarding.scanner_av_requirement')"
                  :description="$t('forwarding.scanner_av_requirement_detail')"
                  :showCloseButton="false"
                  class="mg-bottom maxwidth"
                />
                <cv-select
                  v-model="scanner_primary"
                  :label="$t('forwarding.scanner_primary')"
                  :disabled="busy || loading.listScanners"
                  :invalid-message="error.scanner_providers"
                  ref="scanner_providers"
                  class="mg-bottom maxwidth"
                >
                  <cv-select-option value="">{{
                    $t("forwarding.scanner_choose")
                  }}</cv-select-option>
                  <cv-select-option
                    v-for="provider in scanners"
                    :key="provider.uuid"
                    :value="provider.uuid"
                    >{{ scannerLabel(provider) }}</cv-select-option
                  >
                </cv-select>
                <cv-select
                  v-model="scanner_standby"
                  :label="$t('forwarding.scanner_standby')"
                  :helper-text="$t('forwarding.scanner_standby_helper')"
                  :disabled="busy || loading.listScanners"
                  class="mg-bottom maxwidth"
                >
                  <cv-select-option value="">{{
                    $t("forwarding.scanner_none")
                  }}</cv-select-option>
                  <cv-select-option
                    v-for="provider in scanners"
                    :key="provider.uuid"
                    :value="provider.uuid"
                    >{{ scannerLabel(provider) }}</cv-select-option
                  >
                </cv-select>
                <NsTextInput
                  type="number"
                  min="1024"
                  max="10485760"
                  v-model.number="scanner_max_bytes"
                  :label="$t('forwarding.scanner_max_bytes')"
                  :helper-text="$t('forwarding.scanner_max_bytes_helper')"
                  :invalid-message="error.scanner_max_bytes"
                  :disabled="busy"
                  ref="scanner_max_bytes"
                  class="mg-bottom maxwidth"
                />
                <p class="mg-bottom">
                  {{ $t("forwarding.scanner_provision") }}
                  <cv-link
                    href="https://github.com/geniusdynamics/ns8-kumomta/blob/main/docs/managed-forwarding-scans.md"
                    target="_blank"
                    rel="noopener noreferrer"
                    >{{ $t("forwarding.scanner_docs") }}</cv-link
                  >
                </p>
                <NsInlineNotification
                  v-if="error.listScanners || error.testScanner"
                  kind="error"
                  :title="$t('forwarding.managed_scanner')"
                  :description="error.listScanners || error.testScanner"
                  :showCloseButton="false"
                  class="mg-bottom maxwidth"
                />
                <ul v-if="scannerSaved.length" class="mg-bottom">
                  <li v-for="uuid in scannerSaved" :key="uuid">
                    {{ scannerStatus(uuid) }}
                  </li>
                </ul>
                <NsButton
                  type="button"
                  kind="tertiary"
                  :disabled="busy || !scannerTestEnabled"
                  :loading="loading.testScanner"
                  @click="testScanner"
                  class="mg-bottom"
                  >{{ $t("action.test-managed-scanner") }}</NsButton
                >
              </template>

              <h4 class="mg-bottom">{{ $t("forwarding.inbound") }}</h4>
              <NsToggle
                value="inboundSpamCheck"
                :label="$t('forwarding.inbound_spam_check')"
                v-model="inbound_spam_check"
                :disabled="busy"
                class="mg-bottom"
              >
                <template #tooltip>
                  {{ $t("forwarding.inbound_spam_check_tooltip") }}
                </template>
                <template slot="text-left">{{
                  $t("common.disabled")
                }}</template>
                <template slot="text-right">{{
                  $t("common.enabled")
                }}</template>
              </NsToggle>
              <NsInlineNotification
                v-if="inbound_spam_check && !rspamd_url"
                kind="warning"
                :title="$t('forwarding.no_rspamd')"
                :description="$t('forwarding.no_rspamd_description')"
                :showCloseButton="false"
                class="maxwidth"
              />
              <NsTextInput
                type="number"
                min="1"
                max="365"
                :label="$t('forwarding.inbound_retention_days')"
                v-model.number="inbound_retention_days"
                :helper-text="$t('forwarding.inbound_retention_days_helper')"
                :invalid-message="error.inbound_retention_days"
                :disabled="busy"
                ref="inbound_retention_days"
                class="mg-bottom narrow"
              />
              <NsTextInput
                type="number"
                min="1"
                max="50"
                :label="$t('forwarding.inbound_max_attachment_mb')"
                v-model.number="inbound_max_attachment_mb"
                :helper-text="$t('forwarding.inbound_max_attachment_mb_helper')"
                :invalid-message="error.inbound_max_attachment_mb"
                :disabled="busy"
                ref="inbound_max_attachment_mb"
                class="mg-bottom narrow"
              />

              <h4 class="mg-bottom">{{ $t("forwarding.reports") }}</h4>
              <p class="mg-bottom maxwidth">
                {{ $t("forwarding.reports_description") }}
              </p>
              <NsTextInput
                :label="$t('forwarding.dmarc_reports_address')"
                placeholder="dmarc@reports.example.net"
                v-model.trim="dmarc_reports_address"
                :helper-text="$t('forwarding.dmarc_reports_address_helper')"
                :invalid-message="error.dmarc_reports_address"
                :disabled="busy"
                ref="dmarc_reports_address"
                class="mg-bottom maxwidth"
              />
              <NsTextInput
                :label="$t('forwarding.tls_reports_address')"
                placeholder="tlsrpt@reports.example.net"
                v-model.trim="tls_reports_address"
                :helper-text="$t('forwarding.tls_reports_address_helper')"
                :invalid-message="error.tls_reports_address"
                :disabled="busy"
                ref="tls_reports_address"
                class="mg-bottom maxwidth"
              />
              <cv-select
                :label="$t('forwarding.parsedmarc_module')"
                v-model="parsedmarc_module"
                :helper-text="$t('forwarding.parsedmarc_module_helper')"
                :invalid-message="error.parsedmarc_module"
                :disabled="busy || loading.listParsedmarc"
                ref="parsedmarc_module"
                class="mg-bottom maxwidth"
              >
                <cv-select-option value="">{{
                  $t("forwarding.no_parsedmarc")
                }}</cv-select-option>
                <cv-select-option
                  v-for="mod in parsedmarcOptions"
                  :key="mod.module_id"
                  :value="mod.module_id"
                  >{{ mod.label }}</cv-select-option
                >
              </cv-select>
              <NsInlineNotification
                v-if="error.listParsedmarc"
                kind="warning"
                :title="$t('action.list-parsedmarc-modules')"
                :description="error.listParsedmarc"
                :showCloseButton="false"
                class="maxwidth"
              />
              <cv-toggle
                value="dnsPublish"
                :label="$t('forwarding.dns_publish')"
                v-model="dns_publish"
                :disabled="busy"
                class="mg-bottom"
              >
                <template slot="text-left">{{
                  $t("forwarding.dns_publish_off")
                }}</template>
                <template slot="text-right">{{
                  $t("forwarding.dns_publish_on")
                }}</template>
              </cv-toggle>
              <p class="mg-bottom maxwidth">
                {{ $t("forwarding.dns_publish_helper") }}
              </p>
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
import Inbound from "@/mixins/inbound";
import Email32 from "@carbon/icons-vue/es/email/32";
import Send32 from "@carbon/icons-vue/es/send/32";
import Pending32 from "@carbon/icons-vue/es/pending/32";
import Webhook32 from "@carbon/icons-vue/es/webhook/32";
import Archive32 from "@carbon/icons-vue/es/archive/32";

export default {
  name: "Forwarding",
  mixins: [
    TaskService,
    IconService,
    UtilService,
    QueryParamService,
    PageTitleService,
    ModuleTask,
    Inbound,
  ],
  pageTitle() {
    return this.$t("forwarding.title") + " - " + this.appName;
  },
  data() {
    return {
      q: { page: "forwarding" },
      urlCheckInterval: null,
      counters: [
        { key: "rules", icon: Email32 },
        { key: "destinations", icon: Send32 },
        { key: "pending_destinations", icon: Pending32 },
        { key: "webhooks", icon: Webhook32 },
        { key: "stored_messages", icon: Archive32 },
      ],
      summary: {},
      sendingDomains: [],
      parsedmarcModules: [],
      rspamd_url: "",
      srs_domain: "",
      forward_arc_domain: "",
      forward_max_received: 25,
      reply_domain: "",
      inbound_spam_check: false,
      scanner_mode: "disabled",
      scanner_primary: "",
      scanner_standby: "",
      scanner_max_bytes: 10485760,
      scannerSaved: [],
      scannerSavedMode: "disabled",
      scannerSavedLimit: 10485760,
      scanners: [],
      scannerTests: {},
      inbound_retention_days: 30,
      inbound_max_attachment_mb: 10,
      dmarc_reports_address: "",
      tls_reports_address: "",
      dns_publish: false,
      parsedmarc_module: "",
      loading: {
        getConfiguration: false,
        configureModule: false,
        listParsedmarc: false,
        listScanners: false,
        testScanner: false,
      },
      error: {
        getConfiguration: "",
        configureModule: "",
        listParsedmarc: "",
        listScanners: "",
        testScanner: "",
        scanner_providers: "",
        scanner_max_bytes: "",
        srs_domain: "",
        forward_arc_domain: "",
        forward_max_received: "",
        reply_domain: "",
        inbound_spam_check: "",
        inbound_retention_days: "",
        inbound_max_attachment_mb: "",
        dmarc_reports_address: "",
        tls_reports_address: "",
        parsedmarc_module: "",
      },
    };
  },
  computed: {
    ...mapState(["instanceName", "core", "appName"]),
    busy() {
      return this.loading.getConfiguration || this.loading.configureModule;
    },
    scannerTestEnabled() {
      return (
        this.scanner_mode !== "disabled" &&
        this.scannerSaved.length > 0 &&
        this.scanner_mode === this.scannerSavedMode &&
        this.scanner_primary === (this.scannerSaved[0] || "") &&
        this.scanner_standby === (this.scannerSaved[1] || "") &&
        this.scanner_max_bytes === this.scannerSavedLimit &&
        !this.loading.testScanner
      );
    },
    parsedmarcOptions() {
      const options = this.parsedmarcModules.map((m) => ({
        module_id: m.module_id,
        label:
          (m.ui_name ? `${m.ui_name} (${m.module_id})` : m.module_id) +
          (m.node ? " - " + this.$t("forwarding.node", { node: m.node }) : ""),
      }));
      // keep a configured instance visible even if it is gone
      if (
        this.parsedmarc_module &&
        !options.find((o) => o.module_id === this.parsedmarc_module)
      ) {
        options.push({
          module_id: this.parsedmarc_module,
          label: this.$t("forwarding.module_not_found", {
            module: this.parsedmarc_module,
          }),
        });
      }
      return options;
    },
  },
  created() {
    this.getConfiguration();
    this.listParsedmarcModules();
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
    async getConfiguration() {
      this.loading.getConfiguration = true;
      this.error.getConfiguration = "";
      try {
        const c = await this.runModuleTask("get-configuration");
        this.sendingDomains = (c.domains || []).map((d) => d.domain);
        this.summary = c.inbound_summary || {};
        this.rspamd_url = c.rspamd_url || "";
        this.srs_domain = c.srs_domain || "";
        this.forward_arc_domain = c.forward_arc_domain || "";
        this.forward_max_received = c.forward_max_received || 25;
        this.reply_domain = c.reply_domain || "";
        this.inbound_spam_check = !!c.inbound_spam_check;
        this.scanner_mode = this.scannerSavedMode =
          c.scanner_mode || "disabled";
        this.scannerSaved = c.scanner_providers || [];
        this.scanner_primary = this.scannerSaved[0] || "";
        this.scanner_standby = this.scannerSaved[1] || "";
        this.scanner_max_bytes = this.scannerSavedLimit =
          c.scanner_max_bytes || 10485760;
        this.scannerTests = {};
        this.listScanners();
        this.inbound_retention_days = c.inbound_retention_days || 30;
        this.inbound_max_attachment_mb = c.inbound_max_attachment_mb || 10;
        this.dmarc_reports_address = c.dmarc_reports_address || "";
        this.tls_reports_address = c.tls_reports_address || "";
        this.dns_publish = c.dns_publish === true;
        this.parsedmarc_module = c.parsedmarc_module || "";
        // a configured domain that is no longer a sending domain stays
        // selectable, so saving does not clear it silently
        for (const dom of [this.forward_arc_domain, this.reply_domain]) {
          if (dom && !this.sendingDomains.includes(dom)) {
            this.sendingDomains.push(dom);
          }
        }
      } catch (failure) {
        this.error.getConfiguration = this.taskErrorMessage(failure);
      }
      this.loading.getConfiguration = false;
    },
    async listParsedmarcModules() {
      this.loading.listParsedmarc = true;
      this.error.listParsedmarc = "";
      try {
        const out = await this.runModuleTask("list-parsedmarc-modules");
        this.parsedmarcModules = out.modules || [];
      } catch (failure) {
        this.error.listParsedmarc = this.inboundErrorMessage(failure);
      }
      this.loading.listParsedmarc = false;
    },
    async listScanners() {
      this.loading.listScanners = true;
      this.error.listScanners = "";
      try {
        const out = await this.runModuleTask("list-scanner-providers");
        this.scanners = out.providers || [];
      } catch (failure) {
        this.error.listScanners = this.taskErrorMessage(failure);
      }
      this.loading.listScanners = false;
    },
    scannerLabel(provider) {
      const label = provider.module || provider.uuid;
      return provider.tls_name ? `${label} (${provider.tls_name})` : label;
    },
    scannerStatus(uuid) {
      const provider = this.scanners.find((item) => item.uuid === uuid);
      const state =
        this.scannerTests[uuid] ||
        (provider && provider.state) ||
        "unavailable";
      return this.$t("forwarding.scanner_status", {
        provider: this.scannerLabel(provider || { uuid }),
        state: this.$t("forwarding.scanner_states." + state),
      });
    },
    async testScanner() {
      this.loading.testScanner = true;
      this.error.testScanner = "";
      this.scannerTests = {};
      try {
        const out = await this.runModuleTask("test-managed-scanner", {});
        this.scannerTests = Object.fromEntries(
          (out.providers || []).map((item) => [item.uuid, item.state])
        );
      } catch (failure) {
        this.error.testScanner = this.taskErrorMessage(failure);
      }
      this.listScanners();
      this.loading.testScanner = false;
    },
    validate() {
      this.clearErrors(this);
      if (this.scanner_mode !== "disabled") {
        if (
          !this.scanner_primary ||
          this.scanner_primary === this.scanner_standby
        ) {
          this.error.scanner_providers = this.$t(
            this.scanner_primary
              ? "validation.scanner_distinct"
              : "validation.scanner_provider_required"
          );
          this.focusElement("scanner_providers");
          return false;
        }
        if (
          !Number.isInteger(this.scanner_max_bytes) ||
          this.scanner_max_bytes < 1024 ||
          this.scanner_max_bytes > 10485760
        ) {
          this.error.scanner_max_bytes = this.$t("forwarding.range", {
            min: 1024,
            max: 10485760,
          });
          this.focusElement("scanner_max_bytes");
          return false;
        }
      }
      const numbers = [
        ["forward_max_received", 5, 100],
        ["inbound_retention_days", 1, 365],
        ["inbound_max_attachment_mb", 1, 50],
      ];
      for (const [field, min, max] of numbers) {
        const value = parseInt(this[field], 10);
        if (isNaN(value) || value < min || value > max) {
          this.error[field] = this.$t("forwarding.range", { min, max });
          this.focusElement(field);
          return false;
        }
      }
      const email = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
      for (const field of ["dmarc_reports_address", "tls_reports_address"]) {
        if (this[field] && !email.test(this[field])) {
          this.error[field] = this.$t("validation.invalid_email");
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
        srs_domain: this.srs_domain,
        forward_arc_domain: this.forward_arc_domain,
        forward_max_received: parseInt(this.forward_max_received, 10),
        reply_domain: this.reply_domain,
        inbound_spam_check: this.inbound_spam_check,
        scanner_mode: this.scanner_mode,
        inbound_retention_days: parseInt(this.inbound_retention_days, 10),
        inbound_max_attachment_mb: parseInt(this.inbound_max_attachment_mb, 10),
        dmarc_reports_address: this.dmarc_reports_address,
        tls_reports_address: this.tls_reports_address,
        parsedmarc_module: this.parsedmarc_module,
        dns_publish: this.dns_publish,
      };
      if (this.scanner_mode !== "disabled") {
        data.scanner_providers = [
          this.scanner_primary,
          this.scanner_standby,
        ].filter(Boolean);
        data.scanner_max_bytes = this.scanner_max_bytes;
      }
      try {
        await this.runModuleTask("configure-module", data, {
          title: this.$t("forwarding.saving"),
          hidden: false,
        });
        this.getConfiguration();
      } catch (failure) {
        this.error.configureModule = this.inboundErrorMessage(failure);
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
.maxwidth {
  max-width: 38rem;
}
.narrow {
  max-width: 16rem;
}
.min-height-card {
  min-height: 8rem;
}
</style>
