(function () {
  const QUEUE_KEY = "library-offline-circulation-v1";
  const readQueue = () => { try { return JSON.parse(localStorage.getItem(QUEUE_KEY) || "[]"); } catch (_) { return []; } };
  const writeQueue = queue => localStorage.setItem(QUEUE_KEY, JSON.stringify(queue.slice(-50)));
  const requestId = () => window.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;

  async function flushQueue() {
    if (!navigator.onLine) return;
    const remaining = [];
    for (const item of readQueue()) {
      try {
        const response = await (window.staffFetch || fetch)(item.path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(item.payload) });
        if (!response.ok && (response.status >= 500 || response.status === 429)) remaining.push(item);
      } catch (_) { remaining.push(item); break; }
    }
    writeQueue(remaining);
    updateStatus();
  }

  function enqueue(path, payload) {
    const item = { path, payload: { ...payload, client_request_id: payload.client_request_id || requestId() }, created_at: new Date().toISOString() };
    const queue = readQueue();
    queue.push(item);
    writeQueue(queue);
    updateStatus();
    return item.payload;
  }

  function updateStatus() {
    const queued = readQueue().length;
    document.querySelectorAll("[data-pwa-status]").forEach(node => {
      node.textContent = navigator.onLine ? (queued ? `Online · ${queued} queued` : "Online") : (queued ? `Offline · ${queued} queued` : "Offline mode");
      node.classList.toggle("is-offline", !navigator.onLine);
    });
  }

  window.LibraryOffline = { enqueue, flush: flushQueue, queued: () => readQueue().length };
  window.addEventListener("online", flushQueue);
  window.addEventListener("online", updateStatus);
  window.addEventListener("offline", updateStatus);
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/service-worker.js", { scope: "/" }).catch(() => {});
  document.addEventListener("DOMContentLoaded", updateStatus);
  updateStatus();
}());
