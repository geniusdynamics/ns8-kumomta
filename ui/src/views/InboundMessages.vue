<!--
  Copyright (C) 2026 Genius Dynamics
  SPDX-License-Identifier: GPL-3.0-or-later
-->
<template>
  <cv-grid fullWidth>
    <cv-row>
      <cv-column class="page-title">
        <h2>{{ $t("inbound_messages.title") }}</h2>
      </cv-column>
    </cv-row>
    <cv-row>
      <cv-column>
        <cv-tile light>
          <p class="mg-bottom maxwidth">
            {{ $t("inbound_messages.description") }}
          </p>
          <div class="toolbar">
            <cv-select
              :label="$t('inbound_messages.filter_rule')"
              v-model="q.rule"
              :disabled="loading.query"
              class="filter"
            >
              <cv-select-option value="">{{
                $t("inbound_messages.all_rules")
              }}</cv-select-option>
              <cv-select-option
                v-for="rule in storingRules"
                :key="rule.id"
                :value="rule.id"
                >{{ rule.address }}</cv-select-option
              >
            </cv-select>
            <NsButton
              kind="ghost"
              :icon="Restart20"
              :disabled="loading.query"
              @click="queryMessages(false)"
              >{{ $t("inbound_messages.refresh") }}</NsButton
            >
            <span v-if="!loading.query && !error.query" class="count">{{
              $t("inbound_messages.showing", {
                count: messages.length,
                total: total,
              })
            }}</span>
          </div>
          <NsInlineNotification
            v-if="error.remove && !deleteModal.visible"
            kind="error"
            :title="$t('action.delete-inbound-message')"
            :description="error.remove"
            :showCloseButton="true"
            @close="error.remove = ''"
          />
          <NsDataTable
            :allRows="messages"
            :columns="i18nColumns"
            :rawColumns="columns"
            :sortable="true"
            :pageSizes="[]"
            :overflow-menu="true"
            isSearchable
            :searchPlaceholder="$t('inbound_messages.search')"
            :searchClearLabel="$t('common.clear_search')"
            :noSearchResultsLabel="$t('common.no_search_results')"
            :noSearchResultsDescription="
              $t('common.no_search_results_description')
            "
            :isLoading="loading.query && !messages.length"
            :skeletonRows="5"
            :isErrorShown="!!error.query"
            :errorTitle="$t('action.query-inbound-messages')"
            :errorDescription="error.query"
            @updatePage="tablePage = $event"
          >
            <template slot="empty-state">
              <NsEmptyState :title="$t('inbound_messages.no_messages')">
                <template #description>
                  <div>
                    {{ $t("inbound_messages.no_messages_description") }}
                  </div>
                </template>
              </NsEmptyState>
            </template>
            <template slot="data">
              <cv-data-table-row v-for="row in tablePage" :key="row.id">
                <cv-data-table-cell>{{
                  formatTime(row.received_at)
                }}</cv-data-table-cell>
                <cv-data-table-cell class="break-word">{{
                  row.from || row.mail_from || "-"
                }}</cv-data-table-cell>
                <cv-data-table-cell class="break-word">{{
                  row.rcpt_to
                }}</cv-data-table-cell>
                <cv-data-table-cell class="break-word">
                  <cv-link href="#" @click.prevent="openMessage(row)">{{
                    row.subject || $t("inbound_messages.no_subject")
                  }}</cv-link>
                  <NsTag
                    v-if="row.spam"
                    size="sm"
                    kind="red"
                    :label="$t('inbound_messages.spam', { verdict: row.spam })"
                  />
                </cv-data-table-cell>
                <cv-data-table-cell class="break-word">{{
                  ruleLabel(row.rule_id)
                }}</cv-data-table-cell>
                <cv-data-table-cell>{{
                  row.size | byteFormat
                }}</cv-data-table-cell>
                <cv-data-table-cell>{{ row.attachments }}</cv-data-table-cell>
                <cv-data-table-cell class="table-overflow-menu-cell">
                  <cv-overflow-menu
                    :flip-menu="true"
                    tip-position="top"
                    tip-alignment="end"
                    class="table-overflow-menu"
                  >
                    <cv-overflow-menu-item @click="openMessage(row)">
                      <NsMenuItem
                        :icon="View20"
                        :label="$t('inbound_messages.show')"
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
          <NsButton
            v-if="messages.length && messages.length < total"
            kind="tertiary"
            :icon="ChevronDown20"
            :loading="loading.query"
            :disabled="loading.query"
            class="mg-top"
            @click="queryMessages(true)"
            >{{ $t("inbound_messages.load_more") }}</NsButton
          >
        </cv-tile>
      </cv-column>
    </cv-row>

    <!-- message detail -->
    <NsModal
      size="large"
      :visible="detail.visible"
      @modal-hidden="detail.visible = false"
      @secondary-click="detail.visible = false"
      @primary-click="
        detail.visible = false;
        openDelete(detail.message);
      "
      kind="danger"
    >
      <template slot="title">{{
        detail.message.subject || $t("inbound_messages.no_subject")
      }}</template>
      <template slot="content">
        <cv-skeleton-text
          v-if="loading.fetch"
          :paragraph="true"
          :line-count="8"
        />
        <NsInlineNotification
          v-else-if="error.fetch"
          kind="error"
          :title="$t('action.fetch-inbound-message')"
          :description="error.fetch"
          :showCloseButton="false"
        />
        <template v-else>
          <NsInlineNotification
            kind="info"
            :title="$t('inbound_messages.untrusted')"
            :description="$t('inbound_messages.untrusted_description')"
            :showCloseButton="false"
          />
          <dl class="fields mg-bottom">
            <template v-for="field in detailFields">
              <dt :key="'k' + field.key">{{ field.label }}</dt>
              <dd :key="'v' + field.key" class="break-word">
                {{ field.value }}
              </dd>
            </template>
          </dl>

          <h5 class="mg-bottom-sm">
            {{ $t("inbound_messages.authentication") }}
          </h5>
          <NsCodeSnippet
            v-if="detail.message.authentication"
            :copyTooltip="$t('common.copy_to_clipboard')"
            :copyFeedback="$t('common.copied')"
            :moreText="$t('common.show_more')"
            :lessText="$t('common.show_less')"
            class="mg-bottom"
            >{{ detail.message.authentication }}</NsCodeSnippet
          >
          <p v-else class="mg-bottom">-</p>

          <h5 class="mg-bottom-sm">{{ $t("inbound_messages.text_body") }}</h5>
          <pre v-if="detail.message.text" class="body mg-bottom">{{
            detail.message.text
          }}</pre>
          <p v-else class="mg-bottom">
            {{ $t("inbound_messages.no_text_body") }}
          </p>

          <cv-accordion class="mg-bottom">
            <cv-accordion-item v-if="detail.message.html" :open="false">
              <template slot="title">{{
                $t("inbound_messages.html_source")
              }}</template>
              <template slot="content">
                <p class="helper mg-bottom-sm">
                  {{ $t("inbound_messages.html_source_helper") }}
                </p>
                <!-- shown as escaped text: the HTML is never rendered -->
                <NsCodeSnippet
                  :copyTooltip="$t('common.copy_to_clipboard')"
                  :copyFeedback="$t('common.copied')"
                  :moreText="$t('common.show_more')"
                  :lessText="$t('common.show_less')"
                  >{{ detail.message.html }}</NsCodeSnippet
                >
              </template>
            </cv-accordion-item>
            <cv-accordion-item :open="false">
              <template slot="title">{{
                $t("inbound_messages.headers", {
                  count: (detail.message.headers || []).length,
                })
              }}</template>
              <template slot="content">
                <NsCodeSnippet
                  :copyTooltip="$t('common.copy_to_clipboard')"
                  :copyFeedback="$t('common.copied')"
                  :moreText="$t('common.show_more')"
                  :lessText="$t('common.show_less')"
                  >{{ headersText }}</NsCodeSnippet
                >
              </template>
            </cv-accordion-item>
          </cv-accordion>

          <h5 class="mg-bottom-sm">
            {{ $t("inbound_messages.attachments") }}
          </h5>
          <cv-structured-list v-if="(detail.message.attachments || []).length">
            <template slot="headings">
              <cv-structured-list-heading>{{
                $t("inbound_messages.filename")
              }}</cv-structured-list-heading>
              <cv-structured-list-heading>{{
                $t("inbound_messages.content_type")
              }}</cv-structured-list-heading>
              <cv-structured-list-heading>{{
                $t("inbound_messages.size")
              }}</cv-structured-list-heading>
              <cv-structured-list-heading>{{
                $t("inbound_messages.stored")
              }}</cv-structured-list-heading>
            </template>
            <template slot="items">
              <cv-structured-list-item
                v-for="att in detail.message.attachments"
                :key="att.index"
              >
                <cv-structured-list-data class="break-word">{{
                  att.filename || "-"
                }}</cv-structured-list-data>
                <cv-structured-list-data class="break-word">{{
                  att.content_type
                }}</cv-structured-list-data>
                <cv-structured-list-data>{{
                  att.size | byteFormat
                }}</cv-structured-list-data>
                <cv-structured-list-data>
                  <NsTag
                    size="sm"
                    :kind="att.stored ? 'green' : 'warm-gray'"
                    :label="
                      att.stored
                        ? $t('inbound_messages.attachment_stored')
                        : $t('inbound_messages.attachment_not_stored')
                    "
                  />
                </cv-structured-list-data>
              </cv-structured-list-item>
            </template>
          </cv-structured-list>
          <p v-else>{{ $t("inbound_messages.no_attachments") }}</p>
        </template>
      </template>
      <template slot="secondary-button">{{ $t("common.close") }}</template>
      <template slot="primary-button">{{ $t("common.delete") }}</template>
    </NsModal>

    <!-- delete message -->
    <NsModal
      kind="danger"
      size="default"
      :visible="deleteModal.visible"
      :primaryButtonDisabled="loading.remove"
      :isLoading="loading.remove"
      @modal-hidden="deleteModal.visible = false"
      @secondary-click="deleteModal.visible = false"
      @primary-click="removeMessage"
    >
      <template slot="title">{{
        $t("inbound_messages.delete_message")
      }}</template>
      <template slot="content">
        <p class="mg-bottom">
          {{
            $t("inbound_messages.delete_description", {
              subject: deleteModal.subject || $t("inbound_messages.no_subject"),
            })
          }}
        </p>
        <NsInlineNotification
          v-if="error.remove"
          kind="error"
          :title="$t('action.delete-inbound-message')"
          :description="error.remove"
          :showCloseButton="false"
        />
      </template>
      <template slot="secondary-button">{{ $t("common.cancel") }}</template>
      <template slot="primary-button">{{ $t("common.delete") }}</template>
    </NsModal>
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
import View20 from "@carbon/icons-vue/es/view/20";

const PAGE_SIZE = 50;

export default {
  name: "InboundMessages",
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
    return this.$t("inbound_messages.title") + " - " + this.appName;
  },
  data() {
    return {
      q: { page: "inbound-messages", rule: "" },
      urlCheckInterval: null,
      View20,
      columns: [
        "received_at",
        "from",
        "rcpt_to",
        "subject",
        "rule_id",
        "size",
        "attachments",
      ],
      rules: [],
      messages: [],
      total: 0,
      tablePage: [],
      querySeq: 0,
      detail: { visible: false, message: {} },
      deleteModal: { visible: false, id: "", subject: "" },
      loading: { query: false, fetch: false, remove: false, rules: false },
      error: { query: "", fetch: "", remove: "" },
    };
  },
  computed: {
    ...mapState(["instanceName", "core", "appName"]),
    i18nColumns() {
      return this.columns.map((c) => this.$t("inbound_messages.column_" + c));
    },
    storingRules() {
      const rules = this.rules.filter(
        (r) => r.action === "store" || r.action === "webhook"
      );
      // a rule given in the URL stays selectable even if its action changed
      if (this.q.rule && !rules.find((r) => r.id === this.q.rule)) {
        const rule = this.rules.find((r) => r.id === this.q.rule);
        rules.push(rule || { id: this.q.rule, address: this.q.rule });
      }
      return rules;
    },
    detailFields() {
      const m = this.detail.message;
      const list = (v) => (Array.isArray(v) ? v.join(", ") : v || "-");
      return [
        { key: "from", value: m.from || "-" },
        { key: "to", value: list(m.to) },
        { key: "cc", value: list(m.cc) },
        { key: "date", value: m.date || "-" },
        { key: "received_at", value: this.formatTime(m.received_at) },
        { key: "mail_from", value: m.mail_from || "-" },
        { key: "rcpt_to", value: m.rcpt_to || "-" },
        { key: "rule", value: this.ruleLabel(m.rule_id) },
        { key: "size", value: this.$options.filters.byteFormat(m.size || 0) },
        { key: "spam", value: m.spam || "-" },
      ].map((f) =>
        Object.assign(f, { label: this.$t("inbound_messages.field_" + f.key) })
      );
    },
    headersText() {
      return (this.detail.message.headers || [])
        .map((h) => `${h[0]}: ${h[1]}`)
        .join("\n");
    },
  },
  watch: {
    "q.rule"(value) {
      // URL values may be typed as numbers by the query param service
      if (typeof value !== "string") {
        this.q.rule = String(value);
        return;
      }
      this.queryMessages(false);
    },
  },
  created() {
    this.listRules();
    this.queryMessages(false);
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
    async listRules() {
      this.loading.rules = true;
      try {
        const out = await this.runModuleTask("list-inbound-rules");
        this.rules = out.rules || [];
      } catch (failure) {
        console.error("list-inbound-rules", failure);
      }
      this.loading.rules = false;
    },
    ruleLabel(id) {
      if (!id) {
        return "-";
      }
      const rule = this.rules.find((r) => r.id === id);
      return rule ? rule.address : id;
    },
    async queryMessages(more) {
      this.loading.query = true;
      this.error.query = "";
      const data = { limit: PAGE_SIZE };
      if (this.q.rule) {
        data.rule_id = this.q.rule;
      }
      if (more && this.messages.length) {
        data.before = this.messages[this.messages.length - 1].id;
      }
      // ignore the answer of a query made before the filter changed
      const seq = ++this.querySeq;
      try {
        const out = await this.runModuleTask("query-inbound-messages", data);
        if (seq !== this.querySeq) {
          return;
        }
        const page = out.messages || [];
        this.messages = more ? this.messages.concat(page) : page;
        this.total = out.total || this.messages.length;
      } catch (failure) {
        if (seq !== this.querySeq) {
          return;
        }
        this.error.query = this.inboundErrorMessage(failure);
      }
      this.loading.query = false;
    },
    async openMessage(row) {
      this.error.fetch = "";
      this.detail = { visible: true, message: Object.assign({}, row) };
      this.loading.fetch = true;
      try {
        const out = await this.runModuleTask("fetch-inbound-message", {
          id: row.id,
        });
        this.detail.message = out;
      } catch (failure) {
        this.error.fetch = this.inboundErrorMessage(failure);
      }
      this.loading.fetch = false;
    },
    openDelete(message) {
      this.error.remove = "";
      this.deleteModal = {
        visible: true,
        id: message.id,
        subject: message.subject,
      };
    },
    async removeMessage() {
      this.loading.remove = true;
      this.error.remove = "";
      try {
        await this.runModuleTask(
          "delete-inbound-message",
          { id: this.deleteModal.id },
          { hidden: false }
        );
        const id = this.deleteModal.id;
        this.deleteModal.visible = false;
        if (this.detail.message.id === id) {
          this.detail.visible = false;
        }
        this.messages = this.messages.filter((m) => m.id !== id);
        this.total = Math.max(0, this.total - 1);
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
.mg-bottom-sm {
  margin-bottom: $spacing-03;
}
.mg-top {
  margin-top: $spacing-05;
}
.maxwidth {
  max-width: 50rem;
}
.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: $spacing-05;
  margin-bottom: $spacing-05;
}
.filter {
  min-width: 16rem;
}
.count {
  font-size: 0.75rem;
  color: $text-02;
  padding-bottom: $spacing-03;
}
.fields {
  display: grid;
  grid-template-columns: max-content 1fr;
  gap: $spacing-02 $spacing-05;
}
.fields dt {
  font-weight: 600;
}
.body {
  white-space: pre-wrap;
  word-break: break-word;
  font-family: "IBM Plex Mono", monospace;
  font-size: 0.875rem;
  max-height: 30rem;
  overflow: auto;
  padding: $spacing-05;
  background-color: $ui-01;
  border: 1px solid $ui-03;
}
.helper {
  font-size: 0.75rem;
  color: $text-02;
}
.break-word {
  word-break: break-word;
}
</style>
