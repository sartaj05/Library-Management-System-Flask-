(function () {
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const startButton = document.querySelector("[data-mfa-start]");
  const setup = document.querySelector("[data-mfa-setup]");
  const status = document.querySelector("[data-mfa-message]");

  function message(text, error) {
    if (!status) return;
    status.textContent = text;
    status.classList.toggle("is-error", Boolean(error));
  }

  startButton?.addEventListener("click", async () => {
    startButton.disabled = true;
    message("Preparing your authenticator setup…", false);
    try {
      const response = await fetch("/staff/mfa/setup");
      const result = await response.json();
      if (!response.ok) throw new Error(result.message || "Could not start MFA setup.");
      document.querySelector("[data-mfa-secret]").textContent = result.secret;
      const uri = document.querySelector("[data-mfa-uri]");
      uri.href = result.provisioning_uri;
      uri.hidden = false;
      setup.hidden = false;
      startButton.hidden = true;
      message("Scan the link with your authenticator app, then enter the six-digit code.", false);
    } catch (error) {
      startButton.disabled = false;
      message(error.message, true);
    }
  });

  document.querySelector("[data-mfa-verify]")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    try {
      const response = await fetch("/staff/mfa/setup", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf }, body: JSON.stringify({ code: form.code.value }) });
      const result = await response.json();
      if (!response.ok) throw new Error(result.message || "The verification code was rejected.");
      message(result.message, false);
      window.setTimeout(() => window.location.reload(), 500);
    } catch (error) {
      button.disabled = false;
      message(error.message, true);
    }
  });

  document.querySelector("[data-mfa-disable]")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    try {
      const response = await fetch("/staff/mfa/disable", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf }, body: JSON.stringify({ password: form.password.value }) });
      const result = await response.json();
      if (!response.ok) throw new Error(result.message || "MFA could not be disabled.");
      message(result.message, false);
      window.setTimeout(() => window.location.reload(), 500);
    } catch (error) {
      button.disabled = false;
      message(error.message, true);
    }
  });
})();
