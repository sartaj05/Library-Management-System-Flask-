(function () {
  "use strict";

  if (window.LibraryTheme) return;
  window.LibraryTheme = true;

  const storageKey = "library-theme";
  const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;

  function setTheme(theme) {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem(storageKey, theme); } catch (_) { /* storage can be unavailable */ }
    document.querySelectorAll("[data-theme-toggle]").forEach((button) => {
      const dark = theme === "dark";
      button.setAttribute("aria-pressed", String(dark));
      button.setAttribute("title", dark ? "Use light theme" : "Use dark theme");
      const label = button.querySelector("[data-theme-label]");
      if (label) label.textContent = dark ? "Light" : "Dark";
      const icon = button.querySelector("[data-theme-icon]");
      if (icon) icon.textContent = dark ? "☀" : "☾";
    });
  }

  let saved = null;
  try { saved = localStorage.getItem(storageKey); } catch (_) { /* storage can be unavailable */ }
  setTheme(saved === "dark" || saved === "light" ? saved : (prefersDark ? "dark" : "light"));

  document.addEventListener("DOMContentLoaded", () => {
    if (!document.querySelector("[data-theme-toggle]")) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "theme-toggle theme-toggle-floating";
      button.dataset.themeToggle = "";
      button.innerHTML = '<span data-theme-icon aria-hidden="true">☾</span><span data-theme-label>Dark</span>';
      document.body.append(button);
    }
    document.querySelectorAll("[data-theme-toggle]").forEach((button) => {
      button.addEventListener("click", () => setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));
    });
    setTheme(document.documentElement.dataset.theme || "light");
  });
})();
