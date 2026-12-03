<!--
  Copyright (C) 2026 Genius Dynamics
  SPDX-License-Identifier: GPL-3.0-or-later
-->
<template>
  <cv-grid fullWidth>
    <cv-row>
      <cv-column class="page-title">
        <h2>{{ $t("webhooks.title") }}</h2>
      </cv-column>
    </cv-row>
    <!-- endpoints -->
    <cv-row>
      <cv-column>
        <cv-tile light>
          <h4 class="mg-bottom">{{ $t("webhooks.endpoints") }}</h4>
          <p class="mg-bottom maxwidth">{{ $t("webhooks.description") }}</p>
          <div class="toolbar">
            <NsButton
              kind="secondary"
              :icon="Add20"
              :disabled="loading.list"
              @click="openAdd"
              >{{ $t("webhooks.add_webhook") }}</NsButton
            >
          </div>
          <NsDataTable
            :allRows="webhooks"
            :columns="i18nColumns"
            :rawColumns="columns"
            :sortable="true"
            :pageSizes="[10, 25, 50, 100]"
            :overflow-menu="true"
            :isLoading="loading.list"
            :skeletonRows="3"
            :isErrorShown="!!error.list"
            :errorTitle="$t('action.list-inbound-webhooks')"
            :errorDescription="error.list"
            :itemsPerPageLabel="$t('pagination.items_per_page')"
            :rangeOfTotalItemsLabel="$t('pagination.range_of_total_items')"
            :ofTotalPagesLabel="$t('pagination.of_total_pages')"
            :backwardText="$t('pagination.previous_page')"
            :forwardText="$t('pagination.next_page')"
            :pageNumberLabel="$t('pagination.page_number')"
            @updatePage="tablePage = $event"
          >
            <template slot="empty-state">
              <NsEmptyState :title="$t('webhooks.no_webhooks')">
                <template #description>
                  <div>{{ $t("webhooks.no_webhooks_description") }}</div>
                </template>
              </NsEmptyState>
            </template>
            <template slot="data">
              <cv-data-table-row v-for="row in tablePage" :key="row.id">
                <cv-data-table-cell class="break-word">{{
                  row.url
                }}</cv-data-table-cell>
                <cv-data-table-cell class="break-word">{{
                  row.description || "-"
                }}</cv-data-table-cell>
                <cv-data-table-cell>{{ row.owner || "-" }}</cv-data-table-cell>
                <cv-data-table-cell>
                  <NsTag
                    :kind="row.enabled ? 'green' : 'cool-gray'"
                    :label="
                      row.enabled ? $t('common.enabled') : $t('common.disabled')
                    "
                  />
                </cv-data-table-cell>
                <cv-data-table-cell>{{ row.rules_count }}</cv-data-table-cell>
                <cv-data-table-cell>
                  <template v-if="row.last_delivery_at">
                    <NsTag
                      size="sm"
                      :kind="deliveryStatusKind(row.last_status)"
                      :label="
                        row.last_status
                          ? $t('webhooks.status_' + row.last_status)
                          : '-'
                      "
                    />
                    <div class="helper">
                      {{ formatTime(row.last_delivery_at) }}
                    </div>
                  </template>
                  <span v-else>{{ $t("webhooks.never") }}</span>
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
                    <cv-overflow-menu-item @click="filterDeliveries(row.id)">
                      <NsMenuItem
                        :icon="Filter20"
                        :label="$t('webhooks.show_deliveries')"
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
    <!-- deliveries -->
    <cv-row>
      <cv-column>
        <cv-tile light>
          <h4 class="mg-bottom">{{ $t("webhooks.deliveries") }}</h4>
          <div class="toolbar">
            <cv-select
              :label="$t('webhooks.filter_webhook')"
              v-model="deliveryFilter"
              :disabled="loading.deliveries"
              class="filter"
            >
              <cv-select-option value="">{{
                $t("webhooks.all_webhooks")
              }}</cv-select-option>
              <cv-select-option
                v-for="hook in webhooks"
                :key="hook.id"
                :value="hook.id"
                >{{ webhookLabel(hook.id) }}</cv-select-option
              >
            </cv-select>
            <NsButton
              kind="ghost"
              :icon="Restart20"
              :disabled="loading.deliveries"
              @click="listDeliveries"
              >{{ $t("webhooks.refresh") }}</NsButton
            >
          </div>
          <NsInlineNotification
            v-if="error.replay"
            kind="error"
            :title="$t('action.replay-inbound-webhook-delivery')"
            :description="error.replay"
            :showCloseButton="true"
            @close="error.replay = ''"
          />
          <NsDataTable
            :allRows="deliveries"
            :columns="i18nDeliveryColumns"
            :rawColumns="deliveryColumns"
            :sortable="true"
            :pageSizes="[10, 25, 50, 100]"
            :overflow-menu="true"
            :isLoading="loading.deliveries"
            :skeletonRows="5"
            :isErrorShown="!!error.deliveries"
            :errorTitle="$t('action.list-inbound-webhook-deliveries')"
            :errorDescription="error.deliveries"
            :itemsPerPageLabel="$t('pagination.items_per_page')"
            :rangeOfTotalItemsLabel="$t('pagination.range_of_total_items')"
            :ofTotalPagesLabel="$t('pagination.of_total_pages')"
            :backwardText="$t('pagination.previous_page')"
            :forwardText="$t('pagination.next_page')"
            :pageNumberLabel="$t('pagination.page_number')"
            @updatePage="deliveryPage = $event"
          >
            <template slot="empty-state">
              <NsEmptyState :title="$t('webhooks.no_deliveries')" />
            </template>
            <template slot="data">
              <cv-data-table-row v-for="row in deliveryPage" :key="row.id">
                <cv-data-table-cell>{{
                  formatTime(row.created)
                }}</cv-data-table-cell>
                <cv-data-table-cell class="break-word">{{
                  webhookLabel(row.webhook_id)
                }}</cv-data-table-cell>
                <cv-data-table-cell>{{ row.event }}</cv-data-table-cell>
                <cv-data-table-cell>
                  <NsTag
                    :kind="deliveryStatusKind(row.status)"
                    :label="$t('webhooks.status_' + row.status)"
                  />
                </cv-data-table-cell>
                <cv-data-table-cell>{{ row.attempts }}</cv-data-table-cell>
                <cv-data-table-cell class="break-word">
                  <span v-if="row.last_code">{{ row.last_code }}</span>
                  <div v-if="row.last_error" class="helper">
                    {{ row.last_error }}
                  </div>
                  <span v-if="!row.last_code && !row.last_error">-</span>
                </cv-data-table-cell>
                <cv-data-table-cell>{{
                  row.status === "delivered"
                    ? formatTime(row.delivered_at)
                    : row.status === "pending"
                    ? $t("webhooks.next_attempt", {
                        time: formatTime(row.next_attempt_at),
                      })
                    : "-"
                }}</cv-data-table-cell>
                <cv-data-table-cell class="table-overflow-menu-cell">
                  <cv-overflow-menu
                    :flip-menu="true"
                    tip-position="top"
                    tip-alignment="end"
                    class="table-overflow-menu"
                  >
                    <cv-overflow-menu-item
                      :disabled="!!loading.replay"
                      @click="replay(row)"
                    >
                      <NsMenuItem
                        :icon="Restart20"
                        :label="$t('webhooks.replay')"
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

    <!-- add / edit endpoint -->
    <NsModal
      size="default"
      :visible="modal.visible"
      :primaryButtonDisabled="loading.save"
      :isLoading="loading.save"
      @modal-hidden="modal.visible = false"
      @secondary-click="modal.visible = false"
      @primary-click="saveWebhook"
    >
      <template slot="title">{{
        form.id ? $t("webhooks.edit_webhook") : $t("webhooks.add_webhook")
      }}</template>
      <template slot="content">
        <cv-form @submit.prevent="saveWebhook">
          <NsTextInput
            :label="$t('webhooks.url')"
            v-model.trim="form.url"
            placeholder="https://app.example.org/hooks/mail"
            :helper-text="$t('webhooks.url_helper')"
            :invalid-message="error.url"
            :disabled="loading.save"
            ref="url"
            class="mg-bottom"
          />
          <NsTextInput
            :label="$t('webhooks.description_label')"
            v-model.trim="form.description"
            :invalid-message="error.description"
            :disabled="loading.save"
            ref="description"
            class="mg-bottom"
          />
          <cv-select
            v-if="!form.id"
            :label="$t('webhooks.owner')"
            v-model="form.owner"
            :helper-text="$t('webhooks.owner_helper')"
            :invalid-message="error.owner"
            :disabled="loading.save"
            ref="owner"
            class="mg-bottom"
          >
            <cv-select-option value="">{{
              $t("webhooks.no_owner")
            }}</cv-select-option>
            <cv-select-option
              v-for="name in integrations"
              :key="name"
              :value="name"
              >{{ name }}</cv-select-option
            >
          </cv-select>
          <template v-if="form.id">
            <NsToggle
              value="webhookEnabled"
              :label="$t('webhooks.enabled')"
              v-model="form.enabled"
              :disabled="loading.save"
              class="mg-bottom"
            >
              <template slot="text-left">{{ $t("common.disabled") }}</template>
              <template slot="text-right">{{ $t("common.enabled") }}</template>
            </NsToggle>
            <NsCheckbox
              value="rotateSecret"
              :label="$t('webhooks.rotate_secret')"
              v-model="form.rotate_secret"
              :disabled="loading.save"
            />
            <NsInlineNotification
              v-if="form.rotate_secret"
              kind="warning"
              :title="$t('webhooks.rotate_warning')"
              :description="$t('webhooks.rotate_warning_description')"
              :showCloseButton="false"
            />
          </template>
          <NsInlineNotification
            v-if="error.save"
            kind="error"
            :title="
              form.id
                ? $t('action.update-inbound-webhook')
                : $t('action.add-inbound-webhook')
            "
            :description="error.save"
            :showCloseButton="false"
          />
        </cv-form>
      </template>
      <template slot="secondary-button">{{ $t("common.cancel") }}</template>
      <template slot="primary-button">{{
        form.id ? $t("common.save") : $t("webhooks.add_webhook")
      }}</template>
    </NsModal>

    <!-- secret, shown once -->
    <NsModal
      size="default"
      :visible="secretModal.visible"
      @modal-hidden="closeSecret"
      @primary-click="closeSecret"
    >
      <template slot="title">{{ $t("webhooks.signing_secret") }}</template>
      <template slot="content">
        <NsInlineNotification
          kind="warning"
          :title="$t('webhooks.secret_once')"
          :description="$t('webhooks.secret_once_description')"
          :showCloseButton="false"
        />
        <div class="label">{{ secretModal.url }}</div>
        <NsCodeSnippet
          :copyTooltip="$t('common.copy_to_clipboard')"
          :copyFeedback="$t('common.copied')"
          :moreText="$t('common.show_more')"
          :lessText="$t('common.show_less')"
          hideExpandButton
          class="mg-bottom"
          >{{ secretModal.secret }}</NsCodeSnippet
        >
        <p class="helper">{{ $t("webhooks.secret_usage") }}</p>
      </template>
      <template slot="primary-button">{{
        $t("webhooks.secret_saved")
      }}</template>
    </NsModal>

    <!-- delete -->
    <NsDangerDeleteModal
      :isShown="deleteModal.visible"
      :name="deleteModal.url"
      :title="$t('webhooks.delete_webhook')"
      :warning="$t('common.please_read_carefully')"
      :description="$t('webhooks.delete_description', { url: deleteModal.url })"
      :typeToConfirm="$t('common.type_to_confirm', { name: deleteModal.url })"
      :cancelLabel="$t('common.cancel')"
      :deleteLabel="$t('common.i_understand_delete')"
      :isErrorShown="!!error.remove"
      :errorTitle="$t('action.remove-inbound-webhook')"
      :errorDescription="error.remove"
      :loading="loading.remove"
      @hide="deleteModal.visible = false"
      @confirmDelete="removeWebhook"
    >
      <template v-if="deleteModal.rules" slot="explanation">
        <NsInlineNotification
          kind="warning"
          :title="$t('webhooks.in_use')"
          :description="
            $t('webhooks.in_use_description', { count: deleteModal.rules })
          "
          :showCloseButton="false"
        />
      </template>
    </NsDangerDeleteModal>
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

export default {
  name: "Webhooks",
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
    return this.$t("webhooks.title") + " - " + this.appName;
  },
  data() {
    return {
      q: { page: "webhooks" },
      urlCheckInterval: null,
      columns: [
        "url",
        "description",
        "owner",
        "enabled",
        "rules_count",
        "last_delivery_at",
      ],
      deliveryColumns: [
        "created",
        "webhook_id",
        "event",
        "status",
        "attempts",
        "last_code",
        "delivered_at",
      ],
      webhooks: [],
      tablePage: [],
      deliveries: [],
      deliveryPage: [],
      deliveryFilter: "",
      integrations: [],
      modal: { visible: false },
      form: {
        id: "",
        url: "",
        description: "",
        owner: "",
        enabled: true,
        rotate_secret: false,
      },
      secretModal: { visible: false, url: "", secret: "" },
      deleteModal: { visible: false, id: "", url: "", rules: 0 },
      loading: {
        list: false,
        deliveries: false,
        save: false,
        remove: false,
        replay: "",
      },
      error: {
        list: "",
        deliveries: "",
        save: "",
        remove: "",
        replay: "",
        url: "",
        description: "",
        owner: "",
      },
    };
  },
  computed: {
    ...mapState(["instanceName", "core", "appName"]),
    i18nColumns() {
      return this.columns.map((c) => this.$t("webhooks.column_" + c));
    },
    i18nDeliveryColumns() {
      return this.deliveryColumns.map((c) =>
        this.$t("webhooks.delivery_column_" + c)
      );
    },
  },
  watch: {
    deliveryFilter() {
      this.listDeliveries();
    },
  },
  created() {
    this.listWebhooks();
    this.listDeliveries();
    this.getConfiguration();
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
      try {
        const c = await this.runModuleTask("get-configuration");
        this.integrations = (c.integrations || []).map((i) => i.name);
      } catch (failure) {
        console.error("get-configuration", failure);
      }
    },
    async listWebhooks() {
      this.loading.list = true;
      this.error.list = "";
      try {
        const out = await this.runModuleTask("list-inbound-webhooks");
        this.webhooks = (out.webhooks || []).map((w) =>
          Object.assign({}, w, { rules_count: (w.rules || []).length })
        );
      } catch (failure) {
        this.error.list = this.inboundErrorMessage(failure);
      }
      this.loading.list = false;
    },
    async listDeliveries() {
      this.loading.deliveries = true;
      this.error.deliveries = "";
      const data = { limit: 200 };
      if (this.deliveryFilter) {
        data.webhook_id = this.deliveryFilter;
      }
      try {
        const out = await this.runModuleTask(
          "list-inbound-webhook-deliveries",
          data
        );
        this.deliveries = out.deliveries || [];
      } catch (failure) {
        this.error.deliveries = this.inboundErrorMessage(failure);
      }
      this.loading.deliveries = false;
    },
    filterDeliveries(id) {
      if (this.deliveryFilter === id) {
        this.listDeliveries();
      } else {
        this.deliveryFilter = id;
      }
    },
    webhookLabel(id) {
      const hook = this.webhooks.find((h) => h.id === id);
      if (!hook) {
        return id || "-";
      }
      return hook.description || hook.url;
    },
    openAdd() {
      this.clearErrors(this);
      this.form = {
        id: "",
        url: "",
        description: "",
        owner: "",
        enabled: true,
        rotate_secret: false,
      };
      this.modal.visible = true;
      this.focusElement("url");
    },
    openEdit(row) {
      this.clearErrors(this);
      this.form = {
        id: row.id,
        url: row.url,
        description: row.description || "",
        owner: row.owner || "",
        enabled: row.enabled,
        rotate_secret: false,
      };
      this.modal.visible = true;
    },
    async saveWebhook() {
      this.clearErrors(this);
      if (!/^https:\/\/[^\s/]+/.test(this.form.url)) {
        this.error.url = this.$t("webhooks.url_https");
        this.focusElement("url");
        return;
      }
      let action = "add-inbound-webhook";
      let data = { url: this.form.url, description: this.form.description };
      if (this.form.id) {
        action = "update-inbound-webhook";
        data.id = this.form.id;
        data.enabled = this.form.enabled;
        if (this.form.rotate_secret) {
          data.rotate_secret = true;
        }
      } else if (this.form.owner) {
        data.owner = this.form.owner;
      }
      this.loading.save = true;
      try {
        const out = await this.runModuleTask(action, data, { hidden: false });
        this.modal.visible = false;
        if (out && out.secret) {
          this.secretModal = {
            visible: true,
            url: out.url || this.form.url,
            secret: out.secret,
          };
        }
        this.listWebhooks();
      } catch (failure) {
        this.error.save = this.inboundErrorMessage(failure);
      }
      this.loading.save = false;
    },
    closeSecret() {
      // the secret is not kept in the page once the modal is closed
      this.secretModal = { visible: false, url: "", secret: "" };
    },
    openDelete(row) {
      this.error.remove = "";
      this.deleteModal = {
        visible: true,
        id: row.id,
        url: row.url,
        rules: row.rules_count,
      };
    },
    async removeWebhook() {
      this.loading.remove = true;
      this.error.remove = "";
      try {
        await this.runModuleTask(
          "remove-inbound-webhook",
          { id: this.deleteModal.id },
          { hidden: false }
        );
        if (this.deliveryFilter === this.deleteModal.id) {
          this.deliveryFilter = "";
        }
        this.deleteModal.visible = false;
        this.listWebhooks();
      } catch (failure) {
        this.error.remove = this.inboundErrorMessage(failure);
      }
      this.loading.remove = false;
    },
    async replay(row) {
      this.error.replay = "";
      this.loading.replay = row.id;
      try {
        const out = await this.runModuleTask(
          "replay-inbound-webhook-delivery",
          { id: row.id },
          { hidden: false }
        );
        if (out && out.id) {
          Object.assign(row, out);
        }
        this.listDeliveries();
      } catch (failure) {
        this.error.replay = this.inboundErrorMessage(failure);
      }
      this.loading.replay = "";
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
.helper {
  font-size: 0.75rem;
  color: $text-02;
}
.label {
  font-size: 0.75rem;
  margin-bottom: $spacing-02;
  word-break: break-word;
}
.break-word {
  word-break: break-word;
}
</style>
