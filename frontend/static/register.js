let members = [];

async function addMember(event) {
    event.preventDefault();
    const form = event.currentTarget;
    window.LibraryLoading?.start(form);
    try {
        const response = await staffFetch('/addmember', { method: 'POST', body: new FormData(form) });
        const result = await response.json();
        window.LibraryValidation?.summary(form, result.message || result.error || "Unable to save the member.");
        if (response.ok) {
            form.reset();
            await fetchMembers();
        }
    } catch {
        window.LibraryValidation?.summary(form, 'Unable to save the member.');
    } finally {
        window.LibraryLoading?.stop(form);
    }
}

function searchMembers() {
    const query = document.getElementById('searchInput').value.trim().toLowerCase();
    const table = document.getElementById('memberTableBody');
    table.replaceChildren();
    for (const member of members) {
        const searchFields = [member.member_id, member.institution_id, member.name, member.email,
            member.member_type, member.class_name, member.section, member.department];
        if (!searchFields.some(value => String(value ?? '').toLowerCase().includes(query))) continue;
        const row = table.insertRow();
        const dates = new Date();
        const today = [dates.getFullYear(), String(dates.getMonth() + 1).padStart(2, '0'),
            String(dates.getDate()).padStart(2, '0')].join('-');
        const status = member.active ? (member.expires_on && member.expires_on < today ? 'Expired' : 'Active') : 'Inactive';
        for (const value of [member.member_id, member.institution_id, member.name, member.member_type,
            [member.class_name, member.section].filter(Boolean).join(' / '), member.department, member.expires_on, status]) {
            row.insertCell().textContent = value ?? '';
        }
        const edit = document.createElement('a');
        edit.textContent = 'Edit';
        edit.href = '/members/' + member.member_id + '/edit';
        row.insertCell().append(edit);
    }
}

async function fetchMembers() {
    try {
        const response = await fetch('/members');
        if (!response.ok) throw new Error('Could not load members');
        members = await response.json();
        searchMembers();
    } catch {
        alert('Unable to load members.');
    }
}

window.addEventListener('load', fetchMembers);
