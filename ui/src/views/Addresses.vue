<!--
  Copyright (C) 2026 Genius Dynamics
  SPDX-License-Identifier: GPL-3.0-or-later
-->
<template>
  <cv-grid fullWidth>
    <cv-row>
      <cv-column class="page-title">
        <h2>{{ $t("addresses.title") }}</h2>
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
    <cv-row v-if="!loading.listRules && !error.listRules && !forwardingEnabled">
      <cv-column>
        <NsInlineNotification
          kind="warning"
          :title="$t('addresses.forwarding_off')"
          :description="$t('addresses.forwarding_off_description')"
          :actionLabel="$t('addresses.go_to_forwarding')"
          @action="goToAppPage(instanceName, 'forwarding')"
          :showCloseButton="false"
        />
      </cv-column>
    </cv-row>
    <cv-row>
      <cv-column>
        <cv-tile light>
          <p class="mg-bottom maxwidth">{{ $t("addresses.description") }}</p>
          <div class="toolbar">
            <NsButton
              kind="secondary"
              :icon="Add20"
              :disabled="loading.listRules"
              @click="openCreate"
              >{{ $t("addresses.add_rule") }}</NsButton
            >
            <cv-select
              :label="$t('addresses.filter_domain')"
              v-model="filter.domain"
              class="filter"
            >
              <cv-select-option value="">{{
                $t("addresses.all_domains")
              }}</cv-select-option>
              <cv-select-option
                v-for="dom in ruleDomains"
                :key="dom"
                :value="dom"
                >{{ dom }}</cv-select-option
              >
            </cv-select>
            <cv-select
              :label="$t('addresses.filter_state')"
              v-model="filter.state"
              class="filter"
            >
              <cv-select-option value="">{{
                $t("addresses.all_states")
              }}</cv-select-option>
              <cv-select-option
                v-for="state in states"
                :key="state"
                :value="state"
                >{{ $t("addresses.state_" + state) }}</cv-select-option
              >
            </cv-select>
          </div>
          <NsInlineNotification
            v-if="error.toggle"
            kind="error"
            :title="$t('action.update-inbound-rule')"
            :description="error.toggle"
            :showCloseButton="false"
          />
          <NsDataTable
            :allRows="filteredRules"
            :columns="i18nColumns"
            :rawColumns="columns"
            :sortable="true"
            :pageSizes="[10, 25, 50, 100]"
            :overflow-menu="true"
            isSearchable
            :searchPlaceholder="$t('addresses.search')"
            :searchClearLabel="$t('common.clear_search')"
            :noSearchResultsLabel="$t('common.no_search_results')"
            :noSearchResultsDescription="
              $t('common.no_search_results_description')
            "
            :isLoading="loading.listRules"
            :skeletonRows="5"
            :isErrorShown="!!error.listRules"
            :errorTitle="$t('action.list-inbound-rules')"
            :errorDescription="error.listRules"
            :itemsPerPageLabel="$t('pagination.items_per_page')"
            :rangeOfTotalItemsLabel="$t('pagination.range_of_total_items')"
            :ofTotalPagesLabel="$t('pagination.of_total_pages')"
            :backwardText="$t('pagination.previous_page')"
            :forwardText="$t('pagination.next_page')"
            :pageNumberLabel="$t('pagination.page_number')"
            @updatePage="tablePage = $event"
          >
            <template slot="empty-state">
              <NsEmptyState :title="$t('addresses.no_rules')">
                <template #description>
                  <div>{{ $t("addresses.no_rules_description") }}</div>
                </template>
              </NsEmptyState>
            </template>
            <template slot="data">
              <cv-data-table-row v-for="row in tablePage" :key="row.id">
                <cv-data-table-cell class="break-word">
                  <div class="address">{{ row.address }}</div>
                  <NsTag
                    v-if="row.reply_through"
                    size="sm"
                    kind="purple"
                    :label="$t('addresses.masked')"
                  />
                  <NsTag
                    v-if="row.owner"
                    size="sm"
                    kind="cool-gray"
                    :label="$t('addresses.owner_tag', { owner: row.owner })"
                  />
                </cv-data-table-cell>
                <cv-data-table-cell>{{
                  $t("addresses.action_" + row.action)
                }}</cv-data-table-cell>
                <cv-data-table-cell class="break-word">
                  <template v-if="row.action === 'forward'">
                    <div
                      v-for="dest in row.destinations"
                      :key="dest.id"
                      class="dest"
                    >
                      <span>{{ dest.address }}</span>
                      <NsTag
                        size="sm"
                        :kind="destinationStatusKind(dest.status)"
                        :label="$t('destinations.status_' + dest.status)"
                      />
                    </div>
                  </template>
                  <span v-else-if="row.action === 'webhook'">{{
                    webhookLabel(row.webhook_id)
                  }}</span>
                  <span v-else>-</span>
                </cv-data-table-cell>
                <cv-data-table-cell>
                  <NsTag
                    :kind="ruleStateKind(row.state)"
                    :label="$t('addresses.state_' + row.state)"
                  />
                </cv-data-table-cell>
                <cv-data-table-cell class="break-word">{{
                  row.label || "-"
                }}</cv-data-table-cell>
                <cv-data-table-cell>{{
                  formatTime(row.expires_at)
                }}</cv-data-table-cell>
                <cv-data-table-cell>{{
                  row.max_messages
                    ? row.message_count + " / " + row.max_messages
                    : row.message_count
                }}</cv-data-table-cell>
                <cv-data-table-cell>
                  <NsToggle
                    :value="'enabled-' + row.id"
                    :label="$t('addresses.enabled')"
                    hideLabel
                    small
                    :formItem="false"
                    v-model="row.enabled"
                    :disabled="loading.toggle === row.id"
                    @change="toggleRule(row, $event)"
                  >
                    <template slot="text-left">{{
                      $t("common.disabled")
                    }}</template>
                    <template slot="text-right">{{
                      $t("common.enabled")
                    }}</template>
                  </NsToggle>
                </cv-data-table-cell>
                <cv-data-table-cell class="table-overflow-menu-cell">
                  <cv-overflow-menu
                    :flip-menu="true"
                    tip-position="top"
                    tip-alignment="end"
                    class="table-overflow-menu"
                  >
                    <cv-overflow-menu-item @click="openEdit(row)">
                      <NsMenuItem :icon="Edit20" :label="$t('common.edit')" />
                    </cv-overflow-menu-item>
                    <cv-overflow-menu-item
                      v-if="row.action === 'store' || row.action === 'webhook'"
                      @click="
                        goToAppPage(instanceName, 'inbound-messages', {
                          rule: row.id,
                        })
                      "
                    >
                      <NsMenuItem
                        :icon="Archive20"
                        :label="$t('addresses.view_messages')"
                      />
                    </cv-overflow-menu-item>
                    <cv-overflow-menu-item danger @click="openDelete(row)">
                      <NsMenuItem
                        :icon="TrashCan20"
                        :label="$t('common.delete')"
                      />
                    </cv-overflow-menu-item>
                  </cv-overflow-menu>
                </cv-data-table-cell>
              </cv-data-table-row>
            </template>
          </NsDataTable>
        </cv-tile>
      </cv-column>
    </cv-row>

    <!-- create / edit rule -->
    <NsModal
      size="default"
      :visible="modal.visible"
      :primaryButtonDisabled="loading.save"
      :isLoading="loading.save"
      @modal-hidden="modal.visible = false"
      @secondary-click="modal.visible = false"
      @primary-click="saveRule"
    >
      <template slot="title">{{
        form.id ? $t("addresses.edit_rule") : $t("addresses.add_rule")
      }}</template>
      <template slot="content">
        <cv-form @submit.prevent="saveRule">
          <NsComboBox
            v-model="form.domain"
            :options="domainOptions"
            :title="$t('addresses.domain')"
            :label="$t('addresses.domain_placeholder')"
            :helper-text="$t('addresses.domain_helper')"
            :invalid-message="error.domain"
            :acceptUserInput="true"
            :userInputLabel="$t('addresses.user_input')"
            :disabled="loading.save"
            ref="domain"
            class="mg-bottom"
          />
          <cv-select
            :label="$t('addresses.match')"
            v-model="form.match"
            :invalid-message="error.match"
            :disabled="loading.save"
            ref="match"
            class="mg-bottom"
          >
            <cv-select-option v-for="m in matches" :key="m" :value="m">{{
              $t("addresses.match_" + m)
            }}</cv-select-option>
          </cv-select>
          <NsToggle
            v-if="!form.id && form.match === 'exact'"
            value="generate"
            :label="$t('addresses.generate')"
            v-model="form.generate"
            :disabled="loading.save"
            class="mg-bottom"
          >
            <template #tooltip>{{ $t("addresses.generate_tooltip") }}</template>
            <template slot="text-left">{{ $t("common.disabled") }}</template>
            <template slot="text-right">{{ $t("common.enabled") }}</template>
          </NsToggle>
          <NsTextInput
            v-if="form.match !== 'catch_all'"
            :label="localPartLabel"
            v-model.trim="form.local_part"
            :placeholder="form.generate ? 'amazon' : 'hello'"
            :helper-text="localPartHelper"
            :invalid-message="error.local_part"
            :disabled="loading.save"
            ref="local_part"
            class="mg-bottom"
          />
          <div v-if="addressPreview" class="preview mg-bottom">
            {{ $t("addresses.preview", { address: addressPreview }) }}
          </div>
          <cv-select
            :label="$t('addresses.action')"
            v-model="form.action"
            :invalid-message="error.action"
            :disabled="loading.save"
            ref="action"
            class="mg-bottom"
          >
            <cv-select-option v-for="a in actions" :key="a" :value="a">{{
              $t("addresses.action_" + a)
            }}</cv-select-option>
          </cv-select>
          <div class="helper mg-bottom">
            {{ $t("addresses.action_" + form.action + "_helper") }}
          </div>
          <!-- forward -->
          <template v-if="form.action === 'forward'">
            <NsMultiSelect
              v-model="form.destinations"
              :options="destinationOptions"
              :title="$t('addresses.destinations')"
              :label="$t('addresses.choose_destinations')"
              :helper-text="$t('addresses.destinations_helper')"
              :invalid-message="error.destinations"
              :disabled="loading.save"
              :autoFilter="true"
              :autoHighlight="true"
              filterable
              :selectedLabel="$t('addresses.selected')"
              ref="destinations"
              class="mg-bottom"
            />
            <NsInlineNotification
              v-if="!destinations.length && !loading.listDestinations"
              kind="info"
              :title="$t('addresses.no_destinations')"
              :description="$t('addresses.no_destinations_description')"
              :actionLabel="$t('addresses.go_to_destinations')"
              @action="goToAppPage(instanceName, 'destinations')"
              :showCloseButton="false"
            />
            <NsInlineNotification
              v-if="hasUnverifiedSelected"
              kind="info"
              :title="$t('addresses.unverified_selected')"
              :description="$t('addresses.unverified_selected_description')"
              :showCloseButton="false"
            />
            <NsToggle
              value="replyThrough"
              :label="$t('addresses.reply_through')"
              v-model="form.reply_through"
              :disabled="loading.save || !replyDomain"
              class="mg-bottom"
            >
              <template #tooltip>{{
                $t("addresses.reply_through_tooltip")
              }}</template>
              <template slot="text-left">{{ $t("common.disabled") }}</template>
              <template slot="text-right">{{ $t("common.enabled") }}</template>
            </NsToggle>
            <NsInlineNotification
              v-if="!replyDomain"
              kind="info"
              :title="$t('addresses.reply_domain_missing')"
              :description="$t('addresses.reply_domain_missing_description')"
              :showCloseButton="false"
            />
          </template>
          <!-- webhook -->
          <template v-if="form.action === 'webhook'">
            <cv-select
              :label="$t('addresses.webhook')"
              v-model="form.webhook_id"
              :invalid-message="error.webhook_id"
              :disabled="loading.save"
              ref="webhook_id"
              class="mg-bottom"
            >
              <cv-select-option value="" disabled>{{
                $t("addresses.choose_webhook")
              }}</cv-select-option>
              <cv-select-option
                v-for="hook in webhooks"
                :key="hook.id"
                :value="hook.id"
                >{{ webhookLabel(hook.id) }}</cv-select-option
              >
            </cv-select>
            <NsInlineNotification
              v-if="!webhooks.length && !loading.listWebhooks"
              kind="info"
              :title="$t('addresses.no_webhooks')"
              :description="$t('addresses.no_webhooks_description')"
              :actionLabel="$t('addresses.go_to_webhooks')"
              @action="goToAppPage(instanceName, 'webhooks')"
              :showCloseButton="false"
            />
          </template>
          <!-- parsedmarc -->
          <NsInlineNotification
            v-if="form.action === 'parsedmarc' && !parsedmarcModule"
            kind="warning"
            :title="$t('addresses.parsedmarc_missing')"
            :description="$t('addresses.parsedmarc_missing_description')"
            :showCloseButton="false"
          />
          <!-- relay -->
          <NsInlineNotification
            v-if="
              form.action === 'relay' &&
              form.domain &&
              !routeDomains.includes(form.domain)
            "
            kind="warning"
            :title="$t('addresses.route_missing')"
            :description="$t('addresses.route_missing_description')"
            :showCloseButton="false"
          />
          <NsTextInput
            :label="$t('addresses.label')"
            v-model.trim="form.label"
            :helper-text="$t('addresses.label_helper')"
            :invalid-message="error.label"
            :disabled="loading.save"
            ref="label"
            class="mg-bottom"
          />
          <NsTextInput
            type="date"
            :label="$t('addresses.expires_at')"
            v-model="form.expires"
            :helper-text="$t('addresses.expires_at_helper')"
            :invalid-message="error.expires_at"
            :disabled="loading.save"
            ref="expires_at"
            class="mg-bottom narrow"
          />
          <NsTextInput
            type="number"
            min="0"
            :label="$t('addresses.max_messages')"
            v-model.number="form.max_messages"
            :helper-text="$t('addresses.max_messages_helper')"
            :invalid-message="error.max_messages"
            :disabled="loading.save"
            ref="max_messages"
            class="mg-bottom narrow"
          />
          <cv-select
            v-if="!form.id"
            :label="$t('addresses.owner')"
            v-model="form.owner"
            :helper-text="$t('addresses.owner_helper')"
            :invalid-message="error.owner"
            :disabled="loading.save"
            ref="owner"
            class="mg-bottom"
          >
            <cv-select-option value="">{{
              $t("addresses.no_owner")
            }}</cv-select-option>
            <cv-select-option
              v-for="name in integrations"
              :key="name"
              :value="name"
              >{{ name }}</cv-select-option
            >
          </cv-select>
          <NsTextInput
            :label="$t('addresses.tenant')"
            v-model.trim="form.tenant"
            :helper-text="$t('addresses.tenant_helper')"
            :invalid-message="error.tenant"
            :disabled="loading.save"
            ref="tenant"
            class="mg-bottom"
          />
          <NsToggle
            value="ruleEnabled"
            :label="$t('addresses.enabled')"
            v-model="form.enabled"
            :disabled="loading.save"
            class="mg-bottom"
          >
            <template slot="text-left">{{ $t("common.disabled") }}</template>
            <template slot="text-right">{{ $t("common.enabled") }}</template>
          </NsToggle>
          <NsInlineNotification
            v-if="error.save"
            kind="error"
            :title="
              form.id
                ? $t('action.update-inbound-rule')
                : $t('action.add-inbound-rule')
            "
            :description="error.save"
            :showCloseButton="false"
          />
        </cv-form>
      </template>
      <template slot="secondary-button">{{ $t("common.cancel") }}</template>
      <template slot="primary-button">{{
        form.id ? $t("common.save") : $t("addresses.add_rule")
      }}</template>
    </NsModal>

    <!-- delete rule -->
    <NsDangerDeleteModal
      :isShown="deleteModal.visible"
      :name="deleteModal.address"
      :title="$t('addresses.delete_rule')"
      :warning="$t('common.please_read_carefully')"
      :description="
        $t('addresses.delete_rule_description', {
          address: deleteModal.address,
        })
      "
      :typeToConfirm="
        $t('common.type_to_confirm', { name: deleteModal.address })
      "
      :cancelLabel="$t('common.cancel')"
      :deleteLabel="$t('common.i_understand_delete')"
      :isErrorShown="!!error.remove"
      :errorTitle="$t('action.remove-inbound-rule')"
      :errorDescription="error.remove"
      :loading="loading.remove"
      @hide="deleteModal.visible = false"
      @confirmDelete="removeRule"
    />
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
import Archive20 from "@carbon/icons-vue/es/archive/20";

export default {
  name: "Addresses",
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
    return this.$t("addresses.title") + " - " + this.appName;
  },
  data() {
    return {
      q: { page: "addresses" },
      urlCheckInterval: null,
      Archive20,
      columns: [
        "address",
        "action",
        "destinationsText",
        "state",
        "label",
        "expires_at",
        "message_count",
        "enabled",
      ],
      states: ["active", "disabled", "expired", "unverified", "limit_reached"],
      matches: ["exact", "prefix", "suffix", "catch_all"],
      actions: [
        "forward",
        "relay",
        "reject",
        "drop",
        "store",
        "webhook",
        "parsedmarc",
      ],
      filter: { domain: "", state: "" },
      rules: [],
      tablePage: [],
      forwardingEnabled: true,
      replyDomain: "",
      destinations: [],
      webhooks: [],
      sendingDomains: [],
      routeDomains: [],
      integrations: [],
      parsedmarcModule: "",
      modal: { visible: false },
      form: this.emptyForm(),
      deleteModal: { visible: false, id: "", address: "" },
      loading: {
        getConfiguration: false,
        listRules: false,
        listDestinations: false,
        listWebhooks: false,
        save: false,
        remove: false,
        toggle: "",
      },
      error: {
        getConfiguration: "",
        listRules: "",
        save: "",
        remove: "",
        toggle: "",
        domain: "",
        match: "",
        local_part: "",
        action: "",
        destinations: "",
        webhook_id: "",
        label: "",
        tenant: "",
        owner: "",
        expires_at: "",
        max_messages: "",
        reply_through: "",
      },
    };
  },
  computed: {
    ...mapState(["instanceName", "core", "appName"]),
    i18nColumns() {
      return this.columns.map((c) => this.$t("addresses.column_" + c));
    },
    ruleDomains() {
      return [...new Set(this.rules.map((r) => r.domain))].sort();
    },
    filteredRules() {
      return this.rules.filter(
        (r) =>
          (!this.filter.domain || r.domain === this.filter.domain) &&
          (!this.filter.state || r.state === this.filter.state)
      );
    },
    domainOptions() {
      const all = new Set([
        ...this.routeDomains,
        ...this.ruleDomains,
        ...this.sendingDomains,
      ]);
      if (this.form.domain) {
        all.add(this.form.domain);
      }
      return this.toOptions([...all].sort());
    },
    destinationOptions() {
      return this.destinations.map((d) => ({
        name: d.id,
        value: d.id,
        label:
          d.status === "verified"
            ? d.address
            : `${d.address} (${this.$t("destinations.status_" + d.status)})`,
      }));
    },
    hasUnverifiedSelected() {
      return this.form.destinations.some((id) => {
        const dest = this.destinations.find((d) => d.id === id);
        return dest && dest.status !== "verified";
      });
    },
    localPartLabel() {
      if (this.form.generate) {
        return this.$t("addresses.prefix_optional");
      }
      if (this.form.match === "prefix") {
        return this.$t("addresses.local_part_prefix");
      }
      if (this.form.match === "suffix") {
        return this.$t("addresses.local_part_suffix");
      }
      return this.$t("addresses.local_part");
    },
    localPartHelper() {
      if (this.form.generate) {
        return this.$t("addresses.generate_helper");
      }
      return this.$t("addresses.local_part_helper_" + this.form.match);
    },
    addressPreview() {
      if (!this.form.domain) {
        return "";
      }
      const lp = this.form.local_part;
      switch (this.form.match) {
        case "catch_all":
          return `*@${this.form.domain}`;
        case "prefix":
          return `${lp}*@${this.form.domain}`;
        case "suffix":
          return `*${lp}@${this.form.domain}`;
        default:
          if (this.form.generate) {
            return `${lp ? lp + "." : ""}xxxxxx@${this.form.domain}`;
          }
          return lp ? `${lp}@${this.form.domain}` : "";
      }
    },
  },
  watch: {
    "form.match"(value) {
      if (value !== "exact") {
        this.form.generate = false;
      }
    },
  },
  created() {
    this.getConfiguration();
    this.listRules();
    this.listDestinations();
    this.listWebhooks();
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
    emptyForm() {
      return {
        id: "",
        domain: "",
        match: "exact",
        local_part: "",
        generate: false,
        action: "forward",
        destinations: [],
        reply_through: false,
        webhook_id: "",
        enabled: true,
        expires: "",
        label: "",
        tenant: "",
        owner: "",
        max_messages: 0,
      };
    },
    async getConfiguration() {
      this.loading.getConfiguration = true;
      this.error.getConfiguration = "";
      try {
        const c = await this.runModuleTask("get-configuration");
        this.sendingDomains = (c.domains || []).map((d) => d.domain);
        this.routeDomains = (c.inbound_routes || []).map((r) => r.domain);
        this.integrations = (c.integrations || []).map((i) => i.name);
        this.parsedmarcModule = c.parsedmarc_module || "";
      } catch (failure) {
        this.error.getConfiguration = this.taskErrorMessage(failure);
      }
      this.loading.getConfiguration = false;
    },
    async listRules() {
      this.loading.listRules = true;
      this.error.listRules = "";
      try {
        const out = await this.runModuleTask("list-inbound-rules");
        this.forwardingEnabled = out.forwarding_enabled !== false;
        this.replyDomain = out.reply_through_enabled ? out.reply_domain : "";
        this.rules = (out.rules || []).map((r) =>
          Object.assign({}, r, {
            destinations: r.destinations || [],
            destinationsText: (r.destinations || [])
              .map((d) => d.address)
              .join(" "),
          })
        );
      } catch (failure) {
        this.error.listRules = this.inboundErrorMessage(failure);
      }
      this.loading.listRules = false;
    },
    async listDestinations() {
      this.loading.listDestinations = true;
      try {
        const out = await this.runModuleTask("list-destinations");
        this.destinations = out.destinations || [];
      } catch (failure) {
        console.error("list-destinations", failure);
      }
      this.loading.listDestinations = false;
    },
    async listWebhooks() {
      this.loading.listWebhooks = true;
      try {
        const out = await this.runModuleTask("list-inbound-webhooks");
        this.webhooks = out.webhooks || [];
      } catch (failure) {
        console.error("list-inbound-webhooks", failure);
      }
      this.loading.listWebhooks = false;
    },
    webhookLabel(id) {
      const hook = this.webhooks.find((h) => h.id === id);
      if (!hook) {
        return id || "-";
      }
      return hook.description ? `${hook.description} (${hook.url})` : hook.url;
    },
    openCreate() {
      this.clearErrors(this);
      this.form = this.emptyForm();
      if (this.filter.domain) {
        this.form.domain = this.filter.domain;
      }
      this.modal.visible = true;
    },
    openEdit(rule) {
      this.clearErrors(this);
      this.form = {
        id: rule.id,
        domain: rule.domain,
        match: rule.match,
        local_part: rule.local_part || "",
        generate: false,
        action: rule.action,
        destinations: rule.destinations.map((d) => d.id),
        reply_through: !!rule.reply_through,
        webhook_id: rule.webhook_id || "",
        enabled: rule.enabled,
        expires: rule.expires_at ? rule.expires_at.substring(0, 10) : "",
        label: rule.label || "",
        tenant: rule.tenant || "",
        owner: rule.owner || "",
        max_messages: rule.max_messages || 0,
      };
      this.modal.visible = true;
    },
    validateForm() {
      this.clearErrors(this);
      const f = this.form;
      if (!f.domain) {
        this.error.domain = this.$t("common.required");
        this.focusElement("domain");
        return false;
      }
      if (f.match !== "catch_all" && !f.generate && !f.local_part) {
        this.error.local_part = this.$t("common.required");
        this.focusElement("local_part");
        return false;
      }
      if (f.action === "forward") {
        if (!f.destinations.length) {
          this.error.destinations = this.$t("addresses.destinations_required");
          return false;
        }
        if (f.destinations.length > 10) {
          this.error.destinations = this.$t("addresses.destinations_max");
          return false;
        }
      }
      if (f.action === "webhook" && !f.webhook_id) {
        this.error.webhook_id = this.$t("common.required");
        this.focusElement("webhook_id");
        return false;
      }
      const max = parseInt(f.max_messages, 10);
      if (f.max_messages !== "" && (isNaN(max) || max < 0)) {
        this.error.max_messages = this.$t("validation.invalid_max_messages");
        this.focusElement("max_messages");
        return false;
      }
      return true;
    },
    async saveRule() {
      if (!this.validateForm()) {
        return;
      }
      const f = this.form;
      const data = {
        domain: f.domain,
        action: f.action,
        match: f.match,
        local_part: f.match === "catch_all" ? "" : f.local_part,
        enabled: f.enabled,
        // the date input gives a day: the rule expires at its end (UTC)
        expires_at: f.expires ? f.expires + "T23:59:59Z" : "",
        label: f.label,
        tenant: f.tenant,
        max_messages: parseInt(f.max_messages, 10) || 0,
      };
      if (f.action === "forward") {
        data.destinations = f.destinations;
        data.reply_through = !!this.replyDomain && f.reply_through;
      }
      if (f.action === "webhook") {
        data.webhook_id = f.webhook_id;
      }
      let action = "add-inbound-rule";
      if (f.id) {
        action = "update-inbound-rule";
        data.id = f.id;
      } else {
        if (f.owner) {
          data.owner = f.owner;
        }
        if (f.match === "exact" && f.generate) {
          data.generate = true;
        }
      }
      this.loading.save = true;
      this.error.save = "";
      try {
        await this.runModuleTask(action, data, { hidden: false });
        this.modal.visible = false;
        this.listRules();
        this.listDestinations();
      } catch (failure) {
        this.error.save = this.inboundErrorMessage(failure);
      }
      this.loading.save = false;
    },
    async toggleRule(rule, enabled) {
      this.error.toggle = "";
      this.loading.toggle = rule.id;
      try {
        const out = await this.runModuleTask(
          "update-inbound-rule",
          { id: rule.id, enabled: !!enabled },
          {
            title: enabled
              ? this.$t("addresses.enabling", { address: rule.address })
              : this.$t("addresses.disabling", { address: rule.address }),
            hidden: false,
          }
        );
        if (out && out.state) {
          rule.state = out.state;
          rule.enabled = out.enabled;
        }
      } catch (failure) {
        rule.enabled = !enabled;
        this.error.toggle = this.inboundErrorMessage(failure);
      }
      this.loading.toggle = "";
    },
    openDelete(rule) {
      this.error.remove = "";
      this.deleteModal = { visible: true, id: rule.id, address: rule.address };
    },
    async removeRule() {
      this.loading.remove = true;
      this.error.remove = "";
      try {
        await this.runModuleTask(
          "remove-inbound-rule",
          { id: this.deleteModal.id },
          { hidden: false }
        );
        this.deleteModal.visible = false;
        this.listRules();
        this.listDestinations();
      } catch (failure) {
        this.error.remove = this.inboundErrorMessage(failure);
      }
      this.loading.remove = false;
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
  max-width: 50rem;
}
.narrow {
  max-width: 16rem;
}
.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: $spacing-05;
  margin-bottom: $spacing-05;
}
.filter {
  min-width: 12rem;
}
.address {
  font-weight: 600;
  margin-bottom: $spacing-02;
}
.dest {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: $spacing-02;
}
.preview,
.helper {
  font-size: 0.75rem;
  color: $text-02;
}
.break-word {
  word-break: break-word;
}
</style>
