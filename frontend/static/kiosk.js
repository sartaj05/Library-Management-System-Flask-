document.addEventListener('DOMContentLoaded', () => {
  const tabs = Array.from(document.querySelectorAll('[data-kiosk-tab]'));
  const panels = Array.from(document.querySelectorAll('[data-kiosk-panel]'));
  const status = document.querySelector('[data-kiosk-status]');
  const activity = document.querySelector('[data-kiosk-activity]');
  const clearActivity = document.querySelector('[data-kiosk-clear]');
  const fullscreen = document.querySelector('[data-kiosk-fullscreen]');

  function setStatus(message, tone = '') {
    if (!status) return;
    status.textContent = message;
    status.dataset.tone = tone;
  }

  function activate(mode) {
    tabs.forEach((tab) => {
      const active = tab.dataset.kioskTab === mode;
      tab.classList.toggle('is-active', active);
      tab.setAttribute('aria-selected', String(active));
      tab.tabIndex = active ? 0 : -1;
    });
    panels.forEach((panel) => {
      const active = panel.dataset.kioskPanel === mode;
      panel.hidden = !active;
      panel.classList.toggle('is-active', active);
    });
    const target = document.querySelector(mode === 'checkout' ? '#kiosk-member-reference' : '#kiosk-return-reference');
    target?.focus();
  }

  function addActivity(kind, detail, tone = '') {
    const empty = activity?.querySelector('.kiosk-activity-empty');
    empty?.remove();
    const item = document.createElement('div');
    item.className = 'kiosk-activity-item';
    const label = document.createElement('strong');
    label.textContent = kind;
    const description = document.createElement('small');
    description.textContent = detail;
    if (tone) item.dataset.tone = tone;
    item.append(label, description);
    activity?.prepend(item);
    while (activity && activity.children.length > 8) activity.lastElementChild.remove();
  }

  function clearForm(form) {
    form.reset();
    const firstInput = form.querySelector('input[type="text"]');
    firstInput?.focus();
  }

  async function submitTransaction(form, endpoint, payload, kind, successDetail) {
    window.LibraryLoading?.start(form);
    try {
      if (window.LibraryOffline && !navigator.onLine) {
        window.LibraryOffline.enqueue(endpoint, payload);
        setStatus('Offline: transaction queued and will sync when the connection returns.', 'offline');
        addActivity(kind, 'Queued for sync');
        clearForm(form);
        return;
      }
      const response = await staffFetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const body = await response.json();
      if (!response.ok) {
        setStatus(body.message || body.error || 'Transaction could not be completed.', 'error');
        addActivity(kind, body.message || 'Transaction failed', 'error');
        return;
      }
      setStatus(successDetail(body), 'success');
      addActivity(kind, body.accession ? `${body.accession} · ${body.due_date || 'Returned'}` : 'Completed successfully');
      clearForm(form);
    } catch (_) {
      setStatus('Unable to reach the circulation service. Check the connection and try again.', 'error');
      addActivity(kind, 'Connection error', 'error');
    } finally {
      window.LibraryLoading?.stop(form);
    }
  }

  document.querySelector('[data-kiosk-checkout]')?.addEventListener('submit', (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    if (!form.reportValidity()) return;
    const memberLookup = document.getElementById('kiosk-member-lookup').value;
    const copyLookup = document.getElementById('kiosk-copy-lookup').value;
    const payload = {
      [memberLookup]: document.getElementById('kiosk-member-reference').value.trim(),
      [copyLookup]: document.getElementById('kiosk-copy-reference').value.trim(),
    };
    submitTransaction(form, '/borrow', payload, 'Checkout', (body) => `Checkout complete. Due ${body.due_date}.`);
  });

  document.querySelector('[data-kiosk-return]')?.addEventListener('submit', (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    if (!form.reportValidity()) return;
    const mode = document.getElementById('kiosk-return-lookup').value;
    const payload = { [mode]: document.getElementById('kiosk-return-reference').value.trim() };
    submitTransaction(form, '/return', payload, 'Return', (body) => `Return complete${body.late_fee ? `. Late fee ${body.late_fee}` : ''}.`);
  });

  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => activate(tab.dataset.kioskTab));
    tab.addEventListener('keydown', (event) => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      event.preventDefault();
      const next = tabs[(index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length];
      next.focus();
      activate(next.dataset.kioskTab);
    });
  });

  clearActivity?.addEventListener('click', () => {
    activity.innerHTML = '<div class="kiosk-activity-empty">Completed transactions will appear here during this session.</div>';
    setStatus('Activity cleared. Ready for the next circulation transaction.');
  });

  fullscreen?.addEventListener('click', async () => {
    try {
      if (!document.fullscreenElement) await document.documentElement.requestFullscreen();
      else await document.exitFullscreen();
    } catch (_) {
      setStatus('Fullscreen is unavailable in this browser.', 'error');
    }
  });
  document.addEventListener('fullscreenchange', () => {
    if (fullscreen) fullscreen.textContent = document.fullscreenElement ? 'Exit fullscreen' : 'Enter fullscreen';
  });

  activate('checkout');
});
