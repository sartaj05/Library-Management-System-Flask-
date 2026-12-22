async function returnBook(event) {
    event.preventDefault();
    const form = event.currentTarget;
    window.LibraryLoading?.start(form);
    const reference = document.getElementById('returnReference').value.trim();
    const mode = document.getElementById('returnMode').value;
    let payload = { [mode]: reference };
    try {
        const response = await staffFetch('/return', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const body = await response.json();
        window.LibraryValidation?.summary(form, body.message || body.error || 'Return request complete.');
        if (response.ok) {
            form.querySelector("#returnReference").value = "";
            form.querySelector("#returnReference").focus();
            await loadFees();
        }
    } catch (error) {
        if (window.LibraryOffline && !navigator.onLine) {
            payload = window.LibraryOffline.enqueue('/return', payload);
            window.LibraryValidation?.summary(form, 'Offline: return saved and will sync when the connection returns.');
        } else {
            window.LibraryValidation?.summary(form, 'Unable to return the book. Please try again.');
        }
    } finally {
        window.LibraryLoading?.stop(form);
    }
}

async function loadFees() {
    const table = document.getElementById('returnTableBody');
    try {
        const response = await fetch('/feehistory');
        if (!response.ok) throw new Error('Could not load fees');
        const fees = await response.json();
        table.replaceChildren();
        for (const fee of fees) {
            const row = table.insertRow();
            for (const value of [fee.borrow_id, fee.date, fee.fees, fee.balance_cents ? (fee.paid_cents ? "Partly paid" : "Outstanding") : (fee.waived ? "Settled with waiver" : "Paid")]) {
                row.insertCell().textContent = value;
            }
        }
    } catch (error) {
        table.textContent = 'Could not load late fees.';
    }
}

window.addEventListener('load', loadFees);
