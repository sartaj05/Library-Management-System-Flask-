document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('[data-staff-nav]').forEach((nav) => {
    const toggle = nav.querySelector('[data-staff-nav-toggle]');
    const links = nav.querySelector('[data-staff-nav-links]');
    if (!toggle || !links) return;
    toggle.addEventListener('click', () => {
      const open = links.classList.toggle('is-open');
      toggle.setAttribute('aria-expanded', String(open));
    });
    nav.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && links.classList.contains('is-open')) {
        links.classList.remove('is-open');
        toggle.setAttribute('aria-expanded', 'false');
        toggle.focus();
      }
    });
  });
});
