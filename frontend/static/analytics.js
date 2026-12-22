function makeAnalyticsChart(id, type, labels, values, label, colors) {
  const canvas = document.getElementById(id);
  if (!canvas || !window.LibraryCharts) return;
  const frame = canvas.closest('.analytics-chart-frame') || canvas.parentElement;
  const empty = frame.querySelector('.analytics-chart-empty');
  if (!values.length || values.every((value) => Number(value) === 0)) {
    canvas.hidden = true;
    if (!empty) frame.insertAdjacentHTML('beforeend', '<div class="analytics-chart-empty"><strong>No chart data yet</strong><span>Activity will appear here as the library is used.</span></div>');
    return;
  }
  empty?.remove();
  canvas.hidden = false;
  window.LibraryCharts.draw(canvas, type, labels, values, label, colors);
}

async function loadDashboardAnalytics() {
  const page = document.querySelector('[data-analytics-page]');
  const button = document.getElementById('analytics-refresh');
  const error = document.getElementById('analytics-error');
  page?.setAttribute('aria-busy', 'true');
  if (button) button.disabled = true;
  try {
    const response = await fetch('/api/dashboard/analytics', { headers: { Accept: 'application/json' } });
    if (!response.ok) throw new Error('Analytics request failed');
    const data = await response.json();
    document.getElementById('total-books').textContent = data.summary.total_books;
    document.getElementById('open-loans').textContent = data.summary.borrowed_books;
    document.getElementById('due-soon').textContent = data.due_soon;
    document.getElementById('overdue').textContent = data.overdue;
    makeAnalyticsChart('monthly-loans', 'line', data.monthly_loans.labels, data.monthly_loans.values, 'Loans');
    makeAnalyticsChart('inventory-status', 'doughnut', data.inventory.labels, data.inventory.values, 'Copies', ['#217346', '#f0ad4e', '#d9534f', '#6c757d']);
    makeAnalyticsChart('top-titles', 'bar', data.top_titles.labels, data.top_titles.values, 'Loans');
    const entries = Object.entries(data.reservations);
    document.getElementById('reservation-summary').innerHTML = entries.length
      ? entries.map(([status, count]) => `<div class="d-flex justify-content-between border-bottom py-2"><span>${status}</span><strong>${count}</strong></div>`).join('')
      : '<p class="text-muted">No reservations yet.</p>';
    const updated = document.getElementById('analytics-last-updated');
    if (updated) updated.textContent = `Updated ${new Intl.DateTimeFormat([], { hour: 'numeric', minute: '2-digit' }).format(new Date())}`;
    error?.classList.add('d-none');
  } catch (error) {
    document.getElementById('analytics-error').classList.remove('d-none');
  } finally {
    page?.setAttribute('aria-busy', 'false');
    if (button) button.disabled = false;
  }
}

document.addEventListener('DOMContentLoaded', () => {
  loadDashboardAnalytics();
  const toggle = document.getElementById('analytics-live-toggle');
  let timer = setInterval(() => {
    if (toggle?.checked && !document.hidden) loadDashboardAnalytics();
  }, 30000);
  toggle?.addEventListener('change', () => {
    if (toggle.checked) loadDashboardAnalytics();
  });
  document.getElementById('analytics-refresh')?.addEventListener('click', loadDashboardAnalytics);
  window.addEventListener('beforeunload', () => clearInterval(timer), { once: true });
});
