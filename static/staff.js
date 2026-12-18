function staffFetch(url, options) {
    const headers = new Headers(options.headers);
    headers.set('X-CSRF-Token', document.querySelector('meta[name="csrf-token"]').content);
    return fetch(url, { ...options, headers });
}

function escapeHtml(value) {
    const element = document.createElement('span');
    element.textContent = value ?? '';
    return element.innerHTML;
}
