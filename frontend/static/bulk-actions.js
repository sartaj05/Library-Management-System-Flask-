(function () {
  "use strict";

  function syncAction(form) {
    const select = form.querySelector("[data-action-select]");
    if (!select) return;
    form.querySelectorAll("[data-action-field]").forEach((field) => {
      const visible = field.dataset.actionField === select.value;
      field.hidden = !visible;
      field.querySelectorAll("input, select").forEach((input) => {
        input.disabled = !visible;
        if (visible && field.dataset.actionField === "set_subject") input.required = true;
        else if (input.name === "subject") input.required = false;
        if (visible && field.dataset.actionField === "set_author") input.required = true;
        else if (input.name === "author") input.required = false;
      });
    });
    form.dataset.confirm = select.value === "withdraw" || select.value === "deactivate"
      ? "This is a potentially destructive action. The selected records will be changed and the operation will be audited. Continue?"
      : "This will apply the selected action to the checked records. Continue?";
  }

  function syncSelection(group, form) {
    const items = Array.from(form.querySelectorAll(`[data-select-item="${group}"]`));
    const selected = items.filter((item) => item.checked).length;
    const count = form.querySelector(`[data-selection-count="${group}"]`);
    if (count) count.textContent = `${selected} selected`;
    const all = form.querySelector(`[data-select-all="${group}"]`);
    if (all) {
      all.checked = items.length > 0 && selected === items.length;
      all.indeterminate = selected > 0 && selected < items.length;
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-bulk-form]").forEach((form) => {
      const select = form.querySelector("[data-action-select]");
      if (select) select.addEventListener("change", () => syncAction(form));
      syncAction(form);
      const groups = new Set(Array.from(form.querySelectorAll("[data-select-item]")).map((item) => item.dataset.selectItem));
      groups.forEach((group) => {
        form.querySelectorAll(`[data-select-item="${group}"]`).forEach((item) => item.addEventListener("change", () => syncSelection(group, form)));
        const all = form.querySelector(`[data-select-all="${group}"]`);
        if (all) all.addEventListener("change", () => {
          form.querySelectorAll(`[data-select-item="${group}"]`).forEach((item) => { item.checked = all.checked; });
          syncSelection(group, form);
        });
        syncSelection(group, form);
      });
    });
  });
})();
