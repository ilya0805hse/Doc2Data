(() => {
    const preference = 'doctodata:theme';
    const root = document.documentElement;
    const themeColor = document.querySelector('meta[name="theme-color"]');

    function applyTheme(dark) {
        root.dataset.theme = dark ? 'dark' : 'light';
        themeColor.content = dark ? '#191919' : '#f4f6f9';
    }

    try {
        applyTheme(localStorage.getItem(preference) === 'dark');
    } catch {
        applyTheme(false);
    }

    document.addEventListener('DOMContentLoaded', () => {
        const toggle = document.querySelector('#theme-toggle');
        toggle.setAttribute('aria-pressed', String(root.dataset.theme === 'dark'));
        toggle.addEventListener('click', () => {
            const dark = root.dataset.theme !== 'dark';
            applyTheme(dark);
            toggle.setAttribute('aria-pressed', String(dark));
            try {
                localStorage.setItem(preference, root.dataset.theme);
            } catch {}
        });
    });
})();
