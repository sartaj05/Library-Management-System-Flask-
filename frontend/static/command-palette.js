document.addEventListener('DOMContentLoaded', () => {
  const palette = document.querySelector('[data-command-palette]');
  const trigger = document.querySelector('[data-command-open]');
  if (!palette || !trigger) return;

  const closeButton = palette.querySelector('[data-command-close]');
  const input = palette.querySelector('[data-command-input]');
  const results = palette.querySelector('[data-command-results]');
  const actionLinks = Array.from(document.querySelectorAll('[data-staff-nav-links] a[href]'))
    .map((link) => ({
      kind: 'action',
      title: link.textContent.replace(/\s+/g, ' ').trim(),
      detail: 'Open workspace page',
      url: link.href,
    }))
    .filter((item) => item.title);
  let lastActive = null;
  let searchTimer = null;
  let searchSequence = 0;

  function resultLinks() {
    return Array.from(results.querySelectorAll('.command-palette-result'));
  }

  function setActive(index) {
    const links = resultLinks();
    if (!links.length) return;
    const next = (index + links.length) % links.length;
    links.forEach((link, linkIndex) => {
      const active = linkIndex === next;
      link.classList.toggle('is-active', active);
      link.setAttribute('aria-selected', String(active));
    });
    links[next].focus();
  }

  function moveActive(offset) {
    const links = resultLinks();
    const current = links.indexOf(document.activeElement);
    setActive(current < 0 ? (offset > 0 ? 0 : links.length - 1) : current + offset);
  }

  function render(items, emptyText) {
    results.replaceChildren();
    if (!items.length) {
      const empty = document.createElement('div');
      empty.className = 'command-palette-empty';
      empty.textContent = emptyText;
      results.append(empty);
      return;
    }
    items.forEach((item) => {
      const link = document.createElement('a');
      link.className = 'command-palette-result';
      link.href = item.url;
      link.setAttribute('role', 'option');
      link.setAttribute('aria-selected', 'false');
      const icon = document.createElement('span');
      icon.className = 'command-palette-result-icon';
      icon.setAttribute('aria-hidden', 'true');
      icon.textContent = item.kind === 'book' ? 'BK' : item.kind === 'member' ? 'MB' : 'GO';
      const copy = document.createElement('span');
      copy.className = 'command-palette-result-copy';
      const title = document.createElement('strong');
      title.textContent = item.title;
      const detail = document.createElement('small');
      detail.textContent = item.detail;
      copy.append(title, detail);
      link.append(icon, copy);
      link.addEventListener('mouseenter', () => {
        resultLinks().forEach((candidate) => {
          candidate.classList.remove('is-active');
          candidate.setAttribute('aria-selected', 'false');
        });
        link.classList.add('is-active');
        link.setAttribute('aria-selected', 'true');
      });
      link.addEventListener('keydown', (event) => {
        if (event.key === 'ArrowDown') {
          event.preventDefault();
          moveActive(1);
        } else if (event.key === 'ArrowUp') {
          event.preventDefault();
          moveActive(-1);
        }
      });
      results.append(link);
    });
  }

  function matchingActions(query) {
    const normalized = query.toLowerCase();
    return actionLinks.filter((item) => !normalized || `${item.title} ${item.detail}`.toLowerCase().includes(normalized));
  }

  async function search(query) {
    const sequence = ++searchSequence;
    const actions = matchingActions(query).slice(0, query ? 4 : 8);
    if (query.length < 2) {
      render(actions, query ? 'Type at least 2 characters to search records.' : 'No workspace actions found.');
      return;
    }
    render(actions, 'Searching the workspace...');
    try {
      const response = await fetch(`/api/global-search?q=${encodeURIComponent(query)}`, {
        headers: { Accept: 'application/json' },
      });
      if (!response.ok) throw new Error('Search request failed.');
      const payload = await response.json();
      if (sequence !== searchSequence) return;
      render([...actions, ...(payload.results || [])], 'No matching titles or members.');
    } catch (error) {
      if (sequence !== searchSequence) return;
      render(actions, 'Search is temporarily unavailable.');
    }
  }

  function open() {
    lastActive = document.activeElement;
    palette.hidden = false;
    document.documentElement.classList.add('command-palette-open');
    input.value = '';
    search('');
    input.focus();
  }

  function close() {
    palette.hidden = true;
    document.documentElement.classList.remove('command-palette-open');
    if (lastActive && typeof lastActive.focus === 'function') lastActive.focus();
  }

  trigger.addEventListener('click', open);
  closeButton.addEventListener('click', close);
  palette.addEventListener('click', (event) => {
    if (event.target === palette) close();
  });
  input.addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => search(input.value.trim()), 120);
  });
  input.addEventListener('keydown', (event) => {
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      moveActive(1);
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      moveActive(-1);
    }
  });
  document.addEventListener('keydown', (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      if (palette.hidden) open();
      else close();
    } else if (!palette.hidden && event.key === 'Escape') {
      event.preventDefault();
      close();
    }
  });
});
