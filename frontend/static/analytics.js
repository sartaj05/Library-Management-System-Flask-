function makeAnalyticsChart(id, type, labels, values, label, colors) {
  const canvas = document.getElementById(id);
  if (!canvas || !window.Chart) return;
  new Chart(canvas, {
    type,
    data: { labels, datasets: [{ label, data: values, backgroundColor: colors || 'rgba(33, 115, 70, .65)', borderColor: '#217346', borderWidth: 1 }] },
    options: { responsive: true, plugins: { legend: { display: type === 'doughnut' } }, scales: type === 'doughnut' ? {} : { y: { beginAtZero: true, ticks: { precision: 0 } } } }
  });
}

async function loadDashboardAnalytics() {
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
  } catch (error) {
    document.getElementById('analytics-error').classList.remove('d-none');
  }
}

document.addEventListener('DOMContentLoaded', loadDashboardAnalytics);
