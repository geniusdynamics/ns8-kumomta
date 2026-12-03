//
// Copyright (C) 2026 Genius Dynamics
// SPDX-License-Identifier: GPL-3.0-or-later
//

// Helpers shared by the inbound mail views (addresses, destinations,
// stored messages, webhooks, forwarding settings)
export default {
  methods: {
    // Like taskErrorMessage(), without the parameter prefix: the inbound
    // actions often fail on an id that is not a form field
    inboundErrorMessage(failure) {
      if (failure && failure.validationErrors) {
        const messages = [];
        for (const verr of failure.validationErrors) {
          const key = "validation." + verr.error;
          const msg = this.$te(key) ? this.$t(key) : verr.error;
          if (this.error && verr.parameter in this.error) {
            this.error[verr.parameter] = msg;
          }
          if (!messages.includes(msg)) {
            messages.push(msg);
          }
        }
        return messages.join(" ");
      }
      if (failure && failure.error) {
        return failure.error;
      }
      return this.$t("error.generic_error");
    },
    formatTime(value) {
      if (!value) {
        return "-";
      }
      const date = new Date(value);
      if (isNaN(date.getTime())) {
        return value;
      }
      return date.toLocaleString();
    },
    ruleStateKind(state) {
      return (
        {
          active: "green",
          disabled: "cool-gray",
          expired: "warm-gray",
          unverified: "magenta",
          limit_reached: "red",
        }[state] || "cool-gray"
      );
    },
    destinationStatusKind(status) {
      return (
        { verified: "green", pending: "magenta", missing: "red" }[status] ||
        "cool-gray"
      );
    },
    deliveryStatusKind(status) {
      return (
        { delivered: "green", pending: "magenta", failed: "red" }[status] ||
        "cool-gray"
      );
    },
    // [{name,label,value}] options for NsComboBox / NsMultiSelect
    toOptions(values) {
      return values.map((v) => ({ name: v, label: v, value: v }));
    },
  },
};
