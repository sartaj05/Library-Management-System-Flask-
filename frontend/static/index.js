async function loadStats() {
  try {
      const response = await fetch('/api/stats');
      if (!response.ok) throw new Error('Failed to fetch stats');

      const stats = await response.json();

      // Populate each card with data from backend
      const values = {
        totalBooks: stats.total_books || 0,
        totalMembers: stats.total_members || 0,
        borrowedBooks: stats.borrowed_books || 0,
        returnedBooks: stats.returned_books || 0,
      };
      Object.entries(values).forEach(([id, value]) => {
        const element = document.getElementById(id);
        if (element) element.textContent = value;
      });
  } catch (error) {
      console.error("Error loading stats:", error);
      ["totalBooks", "totalMembers", "borrowedBooks", "returnedBooks"].forEach((id) => {
        const element = document.getElementById(id);
        if (element) element.textContent = "Error";
      });
  }
}

// Load stats when the page is ready
document.addEventListener("DOMContentLoaded", loadStats);
