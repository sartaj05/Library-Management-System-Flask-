// Function to fetch borrowing stats from the Flask API and render the chart
async function loadBorrowingStats() {
  try {
      const response = await fetch('/api/borrowing-stats');
      if (!response.ok) {
          throw new Error('Network response was not ok');
      }
      const data = await response.json();

      // Get months and counts from API response
      const months = data.months;
      const counts = data.counts;

      // Create the chart
      const canvas = document.getElementById('borrowingStatsChart');
      if (window.LibraryCharts) window.LibraryCharts.draw(canvas, 'line', months, counts, 'Books borrowed');
  } catch (error) {
      console.error('Error loading borrowing stats:', error);
  }
}

// Load the chart when the page loads
window.onload = loadBorrowingStats;
