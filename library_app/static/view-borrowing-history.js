async function fetchBorrowingHistory() {
  try {
      const response = await fetch('/api/history');
      if (!response.ok) {
          throw new Error('Failed to fetch borrowing history');
      }

      const historyData = await response.json();
      const tableBody = document.getElementById("borrowingHistoryTableBody");
      tableBody.innerHTML = ''; // Clear existing rows

      historyData.forEach(record => {
          const row = document.createElement("tr");
          row.innerHTML = `
              <td><a href="/loans/${record.borrow_id}">${record.borrow_id}</a></td>
              <td>${record.member_id}</td>
              <td>${record.book_id}</td>
              <td>${record.borrow_date}</td>
              <td>${record.voided_at ? 'Voided' : (record.return_date || 'Open')}</td>
          `;
          tableBody.appendChild(row);
      });
  } catch (error) {
      console.error("Error loading borrowing history:", error);
  }
}

// Fetch borrowing history on page load
document.addEventListener("DOMContentLoaded", fetchBorrowingHistory);
