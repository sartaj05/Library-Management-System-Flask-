(function () {
  if (window.LibraryConfirm) return;

  let dialog;
  let pendingForm;
  let pendingSubmitter;

  function close() {
    if (!dialog) return;
    dialog.remove();
    dialog = null;
    pendingForm = null;
    pendingSubmitter = null;
  }

  function open(form, submitter) {
    pendingForm = form;
    pendingSubmitter = submitter;
    dialog = document.createElement("div");
    dialog.className = "confirm-modal-backdrop";
    dialog.innerHTML = `
      <section class="confirm-modal" role="alertdialog" aria-modal="true" aria-labelledby="confirm-modal-title" aria-describedby="confirm-modal-message">
        <div class="confirm-modal-icon" aria-hidden="true">!</div>
        <div class="confirm-modal-copy">
          <h2 id="confirm-modal-title">Please confirm</h2>
          <p id="confirm-modal-message"></p>
        </div>
        <div class="confirm-modal-actions">
          <button type="button" class="btn btn-outline-secondary" data-confirm-cancel>Cancel</button>
          <button type="button" class="btn btn-danger" data-confirm-accept>Continue</button>
        </div>
      </section>`;
    document.body.appendChild(dialog);
    dialog.querySelector("#confirm-modal-message").textContent = form.dataset.confirm;
    dialog.querySelector("[data-confirm-cancel]").addEventListener("click", close);
    dialog.querySelector("[data-confirm-accept]").addEventListener("click", function () {
      const submittedForm = pendingForm;
      const submittedButton = pendingSubmitter;
      close();
      submittedForm.removeAttribute("data-confirm");
      if (submittedForm.requestSubmit) {
        if (submittedButton) submittedForm.requestSubmit(submittedButton);
        else submittedForm.requestSubmit();
      }
      else submittedForm.submit();
    });
    dialog.addEventListener("click", function (event) {
      if (event.target === dialog) close();
    });
    dialog.querySelector("[data-confirm-cancel]").focus();
  }

  document.addEventListener("submit", function (event) {
    const form = event.target.closest("form[data-confirm]");
    if (!form || form !== event.target || form.dataset.confirming === "true") return;
    event.preventDefault();
    open(form, event.submitter || null);
  }, true);

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && dialog) close();
  });

  window.LibraryConfirm = { open, close };
})();
