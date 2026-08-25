document.addEventListener('DOMContentLoaded', () => {
    const key = 'faultwatch-theme';
    const toggle = document.querySelector('[data-theme-toggle]');
    const apply = theme => {
        document.documentElement.dataset.theme = theme;
        localStorage.setItem(key, theme);
        if (toggle) toggle.setAttribute('aria-label', `Switch to ${theme === 'dark' ? 'light' : 'dark'} mode`);
    };
    apply(localStorage.getItem(key) || 'light');
    toggle?.addEventListener('click', () => apply(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'));
});
