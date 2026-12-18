async function borrowBook(event) {
  event.preventDefault(); // Prevent default form submission
  const memberId = document.getElementById("memberId").value;
  const memberLookup = document.getElementById("memberLookup").value;
  const accession = document.getElementById("accession").value;

  try {
      const response = await staffFetch('/borrow', {
          method: 'POST',
          headers: {
              'Content-Type': 'application/json'
          },
          body: JSON.stringify({ [memberLookup]: memberId, accession })
      });

      if (response.ok) {
          const loan = await response.json();
          alert('Book borrowed. Due ' + loan.due_date + '.');
          loadBorrowHistory(); // Refresh the borrow history table
          document.getElementById("borrowBookForm").reset(); // Clear the form
      } else {
          alert((await response.json()).message);
      }
  } catch (error) {
      console.error("Error:", error);
  }
}

async function loadBorrowHistory() {
  try {
      const response = await fetch('/borrow-history');
      const data = await response.json();

      const tableBody = document.getElementById("borrowTableBody");
      tableBody.innerHTML = ''; // Clear current table rows

      data.forEach(borrow => {
          const row = document.createElement('tr');
          row.innerHTML = `
              <td><a href="/loans/${borrow.borrow_id}">${borrow.borrow_id}</a></td>
              <td>${borrow.member_id}</td>
              <td>${escapeHtml(borrow.accession || borrow.book_id)}</td>
              <td>${borrow.borrow_date}</td>
              <td>${escapeHtml(borrow.due_date)}</td>
          `;
          tableBody.appendChild(row);
      });
  } catch (error) {
      console.error("Error loading borrow history:", error);
  }
}

// Load borrow history when the page loads
window.onload = loadBorrowHistory;
