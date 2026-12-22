(async function () {
  const container = document.getElementById("docs-endpoints");
  const count = document.getElementById("docs-count");
  try {
    const response = await fetch("/openapi.json", { headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error(`OpenAPI request failed (${response.status})`);
    const document = await response.json();
    const operations = Object.entries(document.paths || {}).flatMap(([path, methods]) =>
      Object.entries(methods).map(([method, operation]) => ({ path, method, operation }))
    );
    count.textContent = `${operations.length} operations`;
    if (!operations.length) {
      container.innerHTML = '<p class="docs-error">No API operations are published yet.</p>';
      return;
    }
    operations.sort((left, right) => left.path.localeCompare(right.path) || left.method.localeCompare(right.method));
    for (const item of operations) {
      const details = document.createElement("details");
      details.className = "docs-operation";
      const summary = document.createElement("summary");
      const method = document.createElement("span");
      method.className = "docs-method";
      method.textContent = item.method.toUpperCase();
      const path = document.createElement("code");
      path.className = "docs-path";
      path.textContent = item.path;
      summary.append(method, path);
      const description = document.createElement("p");
      description.className = "docs-description";
      description.textContent = item.operation.summary || item.operation.description || "Library API operation";
      details.append(summary, description);
      container.append(details);
    }
  } catch (error) {
    count.textContent = "Unavailable";
    container.innerHTML = `<p class="docs-error">${error.message}</p>`;
  }
})();
