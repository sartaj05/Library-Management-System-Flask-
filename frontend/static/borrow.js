async function borrowBook(event) {
  event.preventDefault(); // Prevent default form submission
  const form = event.currentTarget;
  window.LibraryLoading?.start(form);
  const memberId = document.getElementById("memberId").value;
  const memberLookup = document.getElementById("memberLookup").value;
  const copyLookup = document.getElementById("copyLookup").value;
  const accession = document.getElementById("accession").value;
  let payload = { [memberLookup]: memberId, [copyLookup]: accession };

  try {
      const response = await staffFetch('/borrow', {
          method: 'POST',
          headers: {
              'Content-Type': 'application/json'
          },
          body: JSON.stringify(payload)
      });

      if (response.ok) {
          const loan = await response.json();
          window.LibraryValidation?.summary(form, 'Book borrowed. Due ' + loan.due_date + '.');
          loadBorrowHistory(); // Refresh the borrow history table
          document.getElementById("memberId").value = "";
          document.getElementById("accession").value = "";
          document.getElementById("memberId").focus();
      } else {
          window.LibraryValidation?.summary(form, (await response.json()).message || 'Unable to borrow this book.');
      }
  } catch (error) {
      if (window.LibraryOffline && !navigator.onLine) {
          payload = window.LibraryOffline.enqueue('/borrow', payload);
          window.LibraryValidation?.summary(form, "Offline: checkout saved and will sync when the connection returns.");
      } else {
          console.error("Error:", error);
          window.LibraryValidation?.summary(form, "Unable to borrow this book. Please try again.");
      }
  } finally {
      window.LibraryLoading?.stop(form);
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

document.getElementById("memberId").addEventListener("keydown", event => {
    if (event.key === "Enter") {
        event.preventDefault();
        document.getElementById("accession").focus();
    }
});
