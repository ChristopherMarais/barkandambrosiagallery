// Open and close the mobile navigation menu immediately without artificial delay or race conditions
let _mobileCloseTimer = null;

function setMobileMenu(open) {
    const mobileMenu = document.getElementById('mobile-menu');
    const backdrop = document.getElementById('mobile-menu-backdrop');
    const toggleBtn = document.getElementById('mobile-menu-toggle');
    if (!mobileMenu) return;

    if (_mobileCloseTimer) {
        clearTimeout(_mobileCloseTimer);
        _mobileCloseTimer = null;
    }

    if (open) {
        mobileMenu.classList.remove('hidden');
        if (backdrop) backdrop.classList.remove('hidden');
        mobileMenu.setAttribute('data-open', 'true');
        if (toggleBtn) toggleBtn.setAttribute('aria-expanded', 'true');
        requestAnimationFrame(function () {
            mobileMenu.classList.remove('opacity-0', 'translate-y-2');
            mobileMenu.classList.add('opacity-100', 'translate-y-0');
            if (backdrop) {
                backdrop.classList.remove('opacity-0');
                backdrop.classList.add('opacity-100');
            }
        });
    } else {
        mobileMenu.setAttribute('data-open', 'false');
        if (toggleBtn) toggleBtn.setAttribute('aria-expanded', 'false');
        mobileMenu.classList.add('opacity-0', 'translate-y-2');
        mobileMenu.classList.remove('opacity-100', 'translate-y-0');
        if (backdrop) {
            backdrop.classList.add('opacity-0');
            backdrop.classList.remove('opacity-100');
        }
        _mobileCloseTimer = setTimeout(function () {
            _mobileCloseTimer = null;
            if (mobileMenu.getAttribute('data-open') === 'false') {
                mobileMenu.classList.add('hidden');
                if (backdrop) backdrop.classList.add('hidden');
            }
        }, 150);
    }
}

function menuToggle() {
    const mobileMenu = document.getElementById('mobile-menu');
    if (!mobileMenu) return;
    setMobileMenu(mobileMenu.getAttribute('data-open') !== 'true');
}

// Close mobile menu when clicking outside, tapping the backdrop, pressing Escape, or tapping a nav link inside it
document.addEventListener('click', function (event) {
    const mobileMenu = document.getElementById('mobile-menu');
    const menu = document.getElementById('mobileMenuWrap');
    if (!mobileMenu || !menu || mobileMenu.getAttribute('data-open') !== 'true') return;

    const backdrop = document.getElementById('mobile-menu-backdrop');
    if (backdrop && event.target === backdrop) {
        event.preventDefault();
        setMobileMenu(false);
        return;
    }

    if (!menu.contains(event.target) || event.target.closest('#mobile-menu a[href]')) {
        setMobileMenu(false);
    }
});

document.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape') return;
    const mobileMenu = document.getElementById('mobile-menu');
    if (mobileMenu && mobileMenu.getAttribute('data-open') === 'true') {
        setMobileMenu(false);
        const toggleBtn = document.getElementById('mobile-menu-toggle');
        if (toggleBtn) toggleBtn.focus();
    }
});

// open and close sections (used for internal page navigation if elements exist)
document.addEventListener('DOMContentLoaded', function () {
    const links = document.querySelectorAll('.section-link');
    const sections = document.querySelectorAll('.section');

    function hideAllSections() {
        sections.forEach(section => {
            section.classList.add('hidden');
        });
    }

    if (sections.length > 0) {
        hideAllSections();
        // Show the first section if mission-section exists, otherwise whatever is first
        const mission = document.getElementById('mission-section');
        if (mission) mission.classList.remove('hidden');
    }

    links.forEach(link => {
        link.addEventListener('click', function () {
            const targetId = this.getAttribute('data-target');
            hideAllSections();
            const target = document.getElementById(targetId);
            if (target) target.classList.toggle('hidden');
        });
    });
});

// load launch status color
document.addEventListener('DOMContentLoaded', function () {
    const statusLinks = document.querySelectorAll('.launch-status');

    statusLinks.forEach(status => {
        const launchStatusColor = status.getAttribute('data-status-color') || 'rgb(75 85 99)';
        status.style.backgroundColor = launchStatusColor;
    });
});
