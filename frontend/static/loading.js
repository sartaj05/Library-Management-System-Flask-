(function () {
  "use strict";

  if (window.LibraryLoading) return;

  function submitButton(form) {
    return form.querySelector('button[type="submit"]:not([disabled]), input[type="submit"]:not([disabled])');
  }

  function start(form, label) {
    if (!form || form.dataset.loadingState === "active") return;
    const button = submitButton(form);
    if (!button) return;
    button.dataset.originalContent = button.innerHTML;
    button.classList.add("is-loading");
    button.setAttribute("aria-disabled", "true");
    button.disabled = true;
    form.dataset.loadingState = "active";
    form.setAttribute("aria-busy", "true");
    if (label) button.dataset.loadingLabel = label;
  }

  function stop(form) {
    if (!form) return;
    const button = form.querySelector(".is-loading");
    if (button) {
      button.innerHTML = button.dataset.originalContent || button.innerHTML;
      delete button.dataset.originalContent;
      delete button.dataset.loadingLabel;
      button.classList.remove("is-loading");
      button.removeAttribute("aria-disabled");
      button.disabled = false;
    }
    delete form.dataset.loadingState;
    form.removeAttribute("aria-busy");
  }

  window.LibraryLoading = { start, stop };

  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (form instanceof HTMLFormElement && form.dataset.loading !== "off") start(form);
  });
})();
