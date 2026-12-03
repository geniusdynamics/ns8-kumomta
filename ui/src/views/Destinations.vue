<!--
  Copyright (C) 2026 Genius Dynamics
  SPDX-License-Identifier: GPL-3.0-or-later
-->
<template>
  <cv-grid fullWidth>
    <cv-row>
      <cv-column class="page-title">
        <h2>{{ $t("destinations.title") }}</h2>
      </cv-column>
    </cv-row>
    <cv-row>
      <cv-column>
        <cv-tile light>
          <p class="mg-bottom maxwidth">
            {{ $t("destinations.description") }}
          </p>
          <NsInlineNotification
            v-if="!loading.list && !error.list && !confirmationLinkAvailable"
            kind="warning"
            :title="$t('destinations.no_confirmation_link')"
            :description="$t('destinations.no_confirmation_link_description')"
            :showCloseButton="false"
          />
          <NsInlineNotification
            v-if="notice"
            kind="success"
            :title="notice"
            :showCloseButton="true"
            @close="notice = ''"
          />
          <NsInlineNotification
            v-if="error.action"
            kind="error"
            :title="error.actionTitle"
            :description="error.action"
            :showCloseButton="true"
            @close="error.action = ''"
          />
          <div class="toolbar">
            <NsButton
              kind="secondary"
              :icon="Add20"
              :disabled="loading.list"
              @click="openAdd"
              >{{ $t("destinations.add_destination") }}</NsButton
            >
          </div>
          <NsDataTable
            :allRows="destinations"
            :columns="i18nColumns"
            :rawColumns="columns"
            :sortable="true"
            :pageSizes="[10, 25, 50, 100]"
            :overflow-menu="true"
            isSearchable
            :searchPlaceholder="$t('destinations.search')"
            :searchClearLabel="$t('common.clear_search')"
            :noSearchResultsLabel="$t('common.no_search_results')"
            :noSearchResultsDescription="
              $t('common.no_search_results_description')
            "
            :isLoading="loading.list"
            :skeletonRows="5"
            :isErrorShown="!!error.list"
            :errorTitle="$t('action.list-destinations')"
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
              <NsEmptyState :title="$t('destinations.no_destinations')">
                <template #description>
                  <div>
                    {{ $t("destinations.no_destinations_description") }}
                  </div>
                </template>
              </NsEmptyState>
            </template>
            <template slot="data">
              <cv-data-table-row v-for="row in tablePage" :key="row.id">
                <cv-data-table-cell class="break-word">{{
                  row.address
                }}</cv-data-table-cell>
                <cv-data-table-cell>
                  <NsTag
                    :kind="destinationStatusKind(row.status)"
                    :label="$t('destinations.status_' + row.status)"
                  />
                </cv-data-table-cell>
                <cv-data-table-cell>{{ row.owner || "-" }}</cv-data-table-cell>
                <cv-data-table-cell>{{ row.rules_count }}</cv-data-table-cell>
                <cv-data-table-cell>{{
                  formatTime(row.created)
                }}</cv-data-table-cell>
                <cv-data-table-cell>{{
                  formatTime(row.verified_at)
                }}</cv-data-table-cell>
                <cv-data-table-cell class="table-overflow-menu-cell">
                  <cv-overflow-menu
                    :flip-menu="true"
                    tip-position="top"
                    tip-alignment="end"
                    class="table-overflow-menu"
                  >
                    <cv-overflow-menu-item
                      v-if="row.status !== 'verified'"
                      :disabled="!!loading.row"
                      @click="resend(row)"
                    >
                      <NsMenuItem
                        :icon="Email20"
                        :label="$t('destinations.resend')"
                      />
                    </cv-overflow-menu-item>
                    <cv-overflow-menu-item
                      v-if="row.status !== 'verified'"
                      :disabled="!!loading.row"
                      @click="openConfirm(row)"
                    >
                      <NsMenuItem
                        :icon="Checkmark20"
                        :label="$t('destinations.confirm_manually')"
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

    <!-- add destination -->
    <NsModal
      size="default"
      :visible="addModal.visible"
      :primaryButtonDisabled="loading.add"
      :isLoading="loading.add"
      @modal-hidden="addModal.visible = false"
      @secondary-click="addModal.visible = false"
      @primary-click="addDestination"
    >
      <template slot="title">{{ $t("destinations.add_destination") }}</template>
      <template slot="content">
        <cv-form @submit.prevent="addDestination">
          <p class="mg-bottom">{{ $t("destinations.add_description") }}</p>
          <NsTextInput
            :label="$t('destinations.address')"
            v-model.trim="addModal.address"
            placeholder="user@example.com"
            :invalid-message="error.address"
            :disabled="loading.add"
            ref="address"
            class="mg-bottom"
          />
          <cv-select
            :label="$t('destinations.owner')"
            v-model="addModal.owner"
            :helper-text="$t('destinations.owner_helper')"
            :invalid-message="error.owner"
            :disabled="loading.add"
            ref="owner"
            class="mg-bottom"
          >
            <cv-select-option value="">{{
              $t("destinations.no_owner")
            }}</cv-select-option>
            <cv-select-option
              v-for="name in integrations"
              :key="name"
              :value="name"
              >{{ name }}</cv-select-option
            >
          </cv-select>
          <NsInlineNotification
            v-if="error.add"
            kind="error"
            :title="$t('action.add-destination')"
            :description="error.add"
            :showCloseButton="false"
          />
        </cv-form>
      </template>
      <template slot="secondary-button">{{ $t("common.cancel") }}</template>
      <template slot="primary-button">{{
        $t("destinations.add_destination")
      }}</template>
    </NsModal>

    <!-- confirm manually -->
    <NsModal
      size="default"
      :visible="confirmModal.visible"
      :primaryButtonDisabled="!!loading.row"
      :isLoading="!!loading.row"
      @modal-hidden="confirmModal.visible = false"
      @secondary-click="confirmModal.visible = false"
      @primary-click="confirmDestination"
    >
      <template slot="title">{{
        $t("destinations.confirm_manually")
      }}</template>
      <template slot="content">
        <NsInlineNotification
          kind="warning"
          :title="$t('destinations.confirm_warning')"
          :description="
            $t('destinations.confirm_warning_description', {
              address: confirmModal.address,
            })
          "
          :showCloseButton="false"
        />
        <NsInlineNotification
          v-if="error.confirm"
          kind="error"
          :title="$t('action.confirm-destination')"
          :description="error.confirm"
          :showCloseButton="false"
        />
      </template>
      <template slot="secondary-button">{{ $t("common.cancel") }}</template>
      <template slot="primary-button">{{
        $t("destinations.confirm_button")
      }}</template>
    </NsModal>

    <!-- delete -->
    <NsDangerDeleteModal
      :isShown="deleteModal.visible"
      :name="deleteModal.address"
      :title="$t('destinations.delete_destination')"
      :warning="$t('common.please_read_carefully')"
      :description="
        $t('destinations.delete_description', {
          address: deleteModal.address,
        })
      "
      :typeToConfirm="
        $t('common.type_to_confirm', { name: deleteModal.address })
      "
      :cancelLabel="$t('common.cancel')"
      :deleteLabel="$t('common.i_understand_delete')"
      :isErrorShown="!!error.remove"
      :errorTitle="$t('action.remove-destination')"
      :errorDescription="error.remove"
      :loading="loading.remove"
      @hide="deleteModal.visible = false"
      @confirmDelete="removeDestination"
    >
      <template v-if="deleteModal.rules" slot="explanation">
        <NsInlineNotification
          kind="warning"
          :title="$t('destinations.in_use')"
          :description="
            $t('destinations.in_use_description', {
              count: deleteModal.rules,
            })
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
  name: "Destinations",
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
    return this.$t("destinations.title") + " - " + this.appName;
  },
  data() {
    return {
      q: { page: "destinations" },
      urlCheckInterval: null,
      columns: [
        "address",
        "status",
        "owner",
        "rules_count",
        "created",
        "verified_at",
      ],
      destinations: [],
      tablePage: [],
      integrations: [],
      confirmationLinkAvailable: true,
      notice: "",
      addModal: { visible: false, address: "", owner: "" },
      confirmModal: { visible: false, id: "", address: "" },
      deleteModal: { visible: false, id: "", address: "", rules: 0 },
      loading: {
        list: false,
        add: false,
        remove: false,
        row: "",
      },
      error: {
        list: "",
        add: "",
        remove: "",
        confirm: "",
        action: "",
        actionTitle: "",
        address: "",
        owner: "",
      },
    };
  },
  computed: {
    ...mapState(["instanceName", "core", "appName"]),
    i18nColumns() {
      return this.columns.map((c) => this.$t("destinations.column_" + c));
    },
  },
  created() {
    this.listDestinations();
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
    async listDestinations() {
      this.loading.list = true;
      this.error.list = "";
      try {
        const out = await this.runModuleTask("list-destinations");
        this.confirmationLinkAvailable =
          out.confirmation_link_available !== false;
        this.destinations = (out.destinations || []).map((d) =>
          Object.assign({}, d, { rules_count: (d.rules || []).length })
        );
      } catch (failure) {
        this.error.list = this.inboundErrorMessage(failure);
      }
      this.loading.list = false;
    },
    openAdd() {
      this.clearErrors(this);
      this.addModal = { visible: true, address: "", owner: "" };
      this.focusElement("address");
    },
    async addDestination() {
      this.clearErrors(this);
      if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(this.addModal.address)) {
        this.error.address = this.$t("validation.invalid_email");
        this.focusElement("address");
        return;
      }
      const data = { address: this.addModal.address };
      if (this.addModal.owner) {
        data.owner = this.addModal.owner;
      }
      this.loading.add = true;
      try {
        const out = await this.runModuleTask("add-destination", data, {
          hidden: false,
        });
        this.addModal.visible = false;
        this.showSent(out);
        this.listDestinations();
      } catch (failure) {
        this.error.add = this.inboundErrorMessage(failure);
      }
      this.loading.add = false;
    },
    showSent(out) {
      if (out && out.status === "verified") {
        this.notice = this.$t("destinations.already_verified", {
          address: out.address,
        });
      } else if (out && out.confirmation_sent) {
        this.notice = this.$t("destinations.confirmation_sent", {
          address: out.address,
        });
      } else if (out) {
        this.notice = this.$t("destinations.confirmation_not_sent", {
          address: out.address,
        });
      }
    },
    async resend(row) {
      this.error.action = "";
      this.notice = "";
      this.loading.row = row.id;
      try {
        const out = await this.runModuleTask(
          "resend-destination-confirmation",
          { id: row.id },
          { hidden: false }
        );
        this.showSent(out);
      } catch (failure) {
        this.error.actionTitle = this.$t(
          "action.resend-destination-confirmation"
        );
        this.error.action = this.inboundErrorMessage(failure);
      }
      this.loading.row = "";
    },
    openConfirm(row) {
      this.error.confirm = "";
      this.confirmModal = { visible: true, id: row.id, address: row.address };
    },
    async confirmDestination() {
      this.error.confirm = "";
      this.loading.row = this.confirmModal.id;
      try {
        await this.runModuleTask(
          "confirm-destination",
          { id: this.confirmModal.id },
          { hidden: false }
        );
        this.confirmModal.visible = false;
        this.listDestinations();
      } catch (failure) {
        this.error.confirm = this.inboundErrorMessage(failure);
      }
      this.loading.row = "";
    },
    openDelete(row) {
      this.error.remove = "";
      this.deleteModal = {
        visible: true,
        id: row.id,
        address: row.address,
        rules: row.rules_count,
      };
    },
    async removeDestination() {
      this.loading.remove = true;
      this.error.remove = "";
      try {
        await this.runModuleTask(
          "remove-destination",
          { id: this.deleteModal.id },
          { hidden: false }
        );
        this.deleteModal.visible = false;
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
.toolbar {
  display: flex;
  align-items: flex-end;
  gap: $spacing-05;
  margin-bottom: $spacing-05;
}
.break-word {
  word-break: break-word;
}
</style>
