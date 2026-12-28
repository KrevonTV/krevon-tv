// common.js: what every portal page shares. The sidebar shell and page
// frame (createPageLayout), the shared dialogs, banners and toasts, the
// role and feature gating of the navigation, and the signed-in user.
//
// Stylesheets. Two sheets stack on every portal page: the page's own
// <link id="theme-css">, which initTheme points at themes/default.css (base
// rules a few older pages still lean on), and themes/portal.css (the
// portal's design system), which this file appends once if the page did
// not link it itself. PORTAL_ASSET_VERSION is the cache-buster on both;
// bump it whenever theme CSS changes in a way users must see at once.
const PORTAL_ASSET_VERSION = 'portal102';
window.PORTAL_ASSET_VERSION = PORTAL_ASSET_VERSION;

function _themeSheetHref(name) {
    return `/static/themes/${name}.css?v=${PORTAL_ASSET_VERSION}`;
}

function initTheme() {
    const baseSheet = document.getElementById('theme-css');
    if (baseSheet) baseSheet.href = _themeSheetHref('default');
    _ensurePortalThemeLoaded();
}

function _ensurePortalThemeLoaded() {
    if (document.getElementById('portal-theme-css')) return;
    const sheet = document.createElement('link');
    sheet.rel = 'stylesheet';
    sheet.id = 'portal-theme-css';
    sheet.href = _themeSheetHref('portal');
    document.head.appendChild(sheet);
}
// Appended straight away, before DOMContentLoaded, so the sidebar shell
// paints with the portal styles in its first frame.
_ensurePortalThemeLoaded();

// The two sides of the server (2026-12-13): WATCH, what a person opens to
// watch and listen; ADMIN, what looks after the server. Each has its own
// menu. The server decides who opens what from krevon/sides.py; this list
// only chooses which menu a page wears, and a test keeps the two in step.
// A TV box's own small portal has one menu, as it always had ('box').
const WATCH_PAGES = [
    '/', '/livetv', '/remote',
    '/static/index.html', '/static/about.html',
    '/static/guide.html', '/static/guide_frame.html',
    '/static/livetv.html', '/static/remote.html',
    '/static/tv_shows.html', '/static/show.html',
    '/static/movies.html', '/static/ppv_movies.html',
    '/static/music.html', '/static/music_artist.html',
    '/static/games.html', '/static/game_system_detail.html',
    '/static/tv_shows_tv.html', '/static/show_tv.html', '/static/movies_tv.html',
];
// Pages that are both: movies, music and games are watched on Watch and
// looked after on Admin, from the same page. Which one it is follows
// where the person is: Admin's menu opens them with ?side=admin, Watch's
// without, and the choice is remembered for the links inside the page
// (an artist, a game system, the PPV and Movies tabs). On Watch nobody
// sees the tools, whoever is signed in (2026-12-13: an admin on Watch
// saw them, and Admin's menu had no way to them).
const MIXED_PAGES = [
    '/static/movies.html', '/static/ppv_movies.html',
    '/static/music.html', '/static/music_artist.html',
    '/static/games.html', '/static/game_system_detail.html',
];
function _rememberedSide() {
    try { return sessionStorage.getItem('krevon-side') || ''; } catch (_) { return ''; }
}
function _rememberSide(side) {
    try { sessionStorage.setItem('krevon-side', side); } catch (_) { /* private mode */ }
}
// Whether the person looks after any part of the server, known before
// /auth/me has answered on this page (kept from the page before).
function _managesKnown() {
    const user = _krevonUserCache || window.krevonUser;
    if (user) return userManages(user);
    try { return sessionStorage.getItem('krevon-manages') === '1'; } catch (_) { return false; }
}
// Pages that are neither side's: they wear the menu of the side the
// person came from, so opening one from Admin doesn't land them in Watch.
const EITHER_SIDE_PAGES = ['/static/about.html'];
function pageSide() {
    let role = window.krevonRole || '';
    if (!role) { try { role = sessionStorage.getItem('krevon-server-role') || ''; } catch (_) {} }
    if (String(role).toLowerCase() === 'player') return 'box';
    const path = location.pathname;
    if (MIXED_PAGES.includes(path) || EITHER_SIDE_PAGES.includes(path)) {
        let asked = '';
        try { asked = new URLSearchParams(location.search).get('side') || ''; } catch (_) {}
        if (asked === 'admin' || asked === 'watch') _rememberSide(asked);
        // Admin's version is only for someone who looks after the server.
        return (_rememberedSide() === 'admin' && _managesKnown()) ? 'admin' : 'watch';
    }
    const side = WATCH_PAGES.includes(path) ? 'watch' : 'admin';
    _rememberSide(side);
    return side;
}
// The page's side once what it follows is known: who is signed in (Admin's
// version of a mixed page is only for someone who looks after the server)
// and whether this is a TV box's own portal. pageSide() answers at once
// from what the page before left behind, and is put right when the
// answers come; a page that draws a different page for each side (Music,
// 2026-12-16) waits for this instead. Opened straight from a link, Admin's
// Music drew Watch's Music under Admin's menu.
async function settleSide() {
    try { await fetchCurrentUser(); } catch (_) { /* nobody signed in: pageSide says Watch */ }
    let role = window.krevonRole || '';
    if (!role) { try { role = sessionStorage.getItem('krevon-server-role') || ''; } catch (_) {} }
    if (!role) {
        try {
            const info = await window.krevonApi.get('stations/server-info');
            role = (info && info.role) || 'standalone';
            window.krevonRole = role;
            try { sessionStorage.setItem('krevon-server-role', role); } catch (_) { /* private mode */ }
        } catch (_) { /* the server didn't say: as pageSide has it */ }
    }
    return pageSide();
}
// A person who looks after any part of the server (the server says the
// same in /auth/me; this is for the menu before that answer is in).
function userManages(user) {
    if (!user) return false;
    if (user.role === 'admin') return true;
    return (user.capabilities || []).some(c => c.startsWith('library.') || c.startsWith('system.'));
}

// Layout components
//
// createMainMenu() now renders the v2 sidebar shell. Old horizontal
// nav was retired 2026-04-23 — same nav items, different chrome.
// Sidebar groups: Media / Manage / System.
// The Remote row only appears on a box that has a player attached; on
// the server, or when the player does not answer, it is left out.
//
// Every page waited for that answer before it drew its menu, and so
// before it drew anything (2026-12-17). The answer the page before had is
// used at once, and asked for again behind the page for the next one; only
// the first page of a visit waits.
const REMOTE_KEPT = 'krevon-remote-attached';
async function _askRemoteAttached() {
    let attached = false;
    try {
        attached = !!(await window.krevonApi.get('player/status/queue_connected')).queue_connected;
    } catch (_) { /* no player here */ }
    try { sessionStorage.setItem(REMOTE_KEPT, attached ? '1' : '0'); } catch (_) { /* private mode */ }
    return attached;
}
async function _remoteNavRow() {
    let kept = null;
    try { kept = sessionStorage.getItem(REMOTE_KEPT); } catch (_) { /* private mode */ }
    let attached;
    if (kept === '1' || kept === '0') {
        attached = kept === '1';
        _askRemoteAttached();
    } else {
        attached = await _askRemoteAttached();
    }
    return attached
        ? `<a class="nav-link" href="/static/remote.html" data-nav="remote" data-cap="watch.remote"><span class="ico">⌘</span><span>Remote</span></a>`
        : '';
}

async function createMainMenu() {
    const remoteItem = await _remoteNavRow();

    // Sidebar layout:
    //   Brand
    //   ── Watch ── Home, Guide, TV Shows, PPV, Live TV, Remote
    //   ── Manage ── Stations, Schedule, Overrides, Sequences, Genres
    //   ── System ── Library, Auto-Extend, Clients, TMDB, Backups,
    //                Logs, Sync (player)
    //   (Clean Station Backups lives as a button on Stations page.)
    //   Footer status
    //
    // .krevon-master-only / .krevon-player-only / .krevon-livetv-nav classes
    // continue to drive show/hide behavior via applyHeadlessNavTweaks +
    // the body-role CSS rules in default.css.
    return `
        <aside class="p-sidebar" role="navigation" aria-label="Primary">
            <div class="brand">
                <img class="brand-logo" src="/static/krevon_logo.png?v=${PORTAL_ASSET_VERSION}"
                     alt="Krevon"
                     onerror="this.parentElement.classList.add('logo-failed'); this.remove();" />
                <span class="brand-dot brand-dot-fallback" aria-hidden="true">K</span>
                <button class="collapse-btn" type="button"
                        onclick="window.krevonCommon.toggleSidebar()"
                        aria-label="Collapse sidebar"
                        title="Collapse sidebar">≡</button>
            </div>

            <!-- Admin's own home. (The way between Watch and Admin is in
                 the account menu at the foot of this menu.) -->
            <div class="nav-group krevon-side-admin krevon-split-only">
                <a class="nav-link" href="/admin" data-nav="admin-home"><span class="ico">⌂</span><span>Overview</span></a>
            </div>

            <!-- Admin's media: the same headings Watch has, leading to
                 where each is looked after (editing, prices, credits,
                 uploads). Watch's own rows show none of that. -->
            <div class="nav-group krevon-master-only krevon-side-admin krevon-split-only">
                <div class="nav-label">Media</div>
                <a class="nav-link" href="/static/tv_shows_admin.html" data-nav="tv-shows" data-feature="tvshows" data-cap="library.browse"><span class="ico">▷</span><span>TV Shows</span></a>
                <a class="nav-link" href="/static/ppv_movies.html?side=admin" data-nav="movies" data-cap="library.browse"><span class="ico">⚏</span><span>Movies</span></a>
                <a class="nav-link" href="/static/music.html?side=admin" data-nav="music" data-feature="music" data-cap="library.browse"><span class="ico">♪</span><span>Music</span></a>
                <a class="nav-link" href="/static/games.html?side=admin" data-nav="games" data-feature="games" data-cap="library.browse"><span class="ico">◉</span><span>Games</span></a>
            </div>

            <div class="nav-group krevon-side-watch">
                <div class="nav-label">Watch</div>
                <a class="nav-link" href="/" data-nav="home"><span class="ico">⌂</span><span>Home</span></a>
                <a class="nav-link" href="/static/guide.html" data-nav="guide"><span class="ico">▤</span><span>Guide</span></a>
                <!-- Watch Live TV: HLS broadcaster picker. Shown on every
                     portal — master, player, and standalone — since
                     the stream is served by master in all topologies.
                     Moved under Guide + renamed from "Watch TV"
                     (2026-06-11). -->
                <a class="nav-link krevon-watchtv-nav" href="/livetv" data-nav="watchtv" data-cap="watch.livetv"><span class="ico">▶</span><span>Watch Live TV</span></a>
                <a class="nav-link" href="/static/tv_shows.html" data-nav="tv-shows" data-feature="tvshows"><span class="ico">▷</span><span>TV Shows</span></a>
                <!-- Movies cluster — PPV + Movies tabs (2026-06-11).
                     PPV is the DEFAULT tab (by design), so the row lands
                     on ppv_movies.html; the PPV tab keeps its
                     data-feature="ppv" gating inside the strip. -->
                <a class="nav-link" href="/static/ppv_movies.html" data-nav="movies"><span class="ico">⚏</span><span>Movies</span></a>
                <a class="nav-link krevon-feature-music" href="/static/music.html" data-nav="music" data-feature="music"><span class="ico">♪</span><span>Music</span></a>
                <a class="nav-link krevon-feature-games" href="/static/games.html" data-nav="games" data-feature="games"><span class="ico">◉</span><span>Games</span></a>
                ${remoteItem}
            </div>

            <div class="nav-group krevon-master-only krevon-side-admin">
                <div class="nav-label">Manage</div>
                <a class="nav-link krevon-master-only" href="/static/stations.html" data-nav="stations" data-cap="library.stations.view"><span class="ico">▦</span><span>Stations</span></a>
                <!-- Schedule cluster — only the top-level Schedule
                     entry is in the sidebar. Overrides / Sequences /
                     Auto-Extend live as sub-nav tabs at the top of
                     the Schedule page so the sidebar isn't four lines
                     for one concept. The data-nav values for the
                     sibling pages are still set on each page so the
                     sidebar's active-state highlight on Schedule
                     follows you to those tabs. -->
                <!-- Lineup became the default scheduler when the fleet
                     graduated to rules (2026-09-25); the legacy grid is
                     a demoted tab behind it, gated by the legacy_grid
                     feature flag. -->
                <a class="nav-link krevon-master-only" href="/static/lineup.html" data-nav="schedule" data-cap="library.schedule.view"><span class="ico">▣</span><span>Schedule</span></a>
                <!-- Curation cluster — Genres / Tags / Adult share one
                     sidebar row (consolidation 2026-06-11); each page
                     carries a p-subnav tab strip and _NAV_PARENT_OF
                     maps their data-nav keys back here. -->
                <a class="nav-link krevon-master-only" href="/static/genres.html" data-nav="curation" data-cap="library.genres"><span class="ico">⚐</span><span>Curation</span></a>
                <!-- The printable guide was a button on Watch's Guide page;
                     Watch shows no tools now, so it has a row here. -->
                <a class="nav-link krevon-master-only krevon-split-only" href="/static/program_guide.html" data-nav="program-guide" data-cap="system.exports"><span class="ico">⎙</span><span>Program Guide</span></a>
            </div>

            <div class="nav-group krevon-side-admin">
                <div class="nav-label">System</div>
                <!-- Library Admin cluster — Library / Convert / Commercials
                     share one sidebar row (Commercials folded in
                     2026-06-11: it IS library management — era-tagged
                     media, ingest, bucket health; Incoming joined
                     2026-09-30). Each page carries the p-subnav tab
                     strip; _NAV_PARENT_OF maps 'transcode',
                     'commercials' + 'incoming' back here. -->
                <a class="nav-link krevon-master-only" href="/static/library.html" data-nav="library" data-cap="library.browse"><span class="ico">≣</span><span>Library Admin <span id="nav-library-reconcile-badge" style="margin-left:0.4em;color:#ff9357;"></span></span></a>
                <!-- Stream Settings cluster — single sidebar entry for
                     both Live TV and PPV. Each page carries its own
                     p-subnav tab strip; _NAV_PARENT_OF maps both data-nav
                     keys back to this row so the highlight follows. -->
                <a class="nav-link krevon-master-only" href="/static/livetv_settings.html" data-nav="stream-settings" data-cap="system.livetv"><span class="ico">▶</span><span>Stream Settings</span></a>
                <!-- Server cluster — Health (clients) / Users / Features /
                     API Keys / Backups / Logs share one sidebar row
                     (consolidation 2026-06-11). The Users tab inside the
                     strip keeps its krevon-admin-only gating. The printable
                     guide is not in the sidebar: it is a master-only
                     "Program Guide" button on the Guide page. -->
                <a class="nav-link krevon-master-only" href="/static/clients.html" data-nav="server" data-cap="system.clients"><span class="ico">▥</span><span>Server</span></a>
                <!-- Player-only: link to portal-styled controllers
                     page. Page is served from master like every other
                     /static/* page; its JS calls the LOCAL player's
                     /player/emulator/* endpoints (same origin). The
                     older standalone /emulator route on Mac player
                     stays as a backwards-compat URL. -->
                <a class="nav-link krevon-player-only" href="/static/controllers.html" data-nav="controllers" data-feature="games" style="display:none"><span class="ico">◉</span><span>Controllers</span></a>
                <a class="nav-link krevon-player-only" href="/static/player_channels.html" data-nav="player-channels" style="display:none"><span class="ico">▤</span><span>Channel Visibility</span></a>
                <button class="nav-link krevon-player-only" type="button" style="display:none"
                        onclick="window.krevonCommon.openSyncModal(event); return false;"><span class="ico">⟲</span><span>Sync</span></button>
            </div>

            <!-- Who is signed in (2026-12-13): their initial in their
                 colour (a photo later), their name and tier. Pressing it
                 opens what belongs to the person: the way between Watch
                 and Admin, for whoever looks after some part of the
                 server, and signing out. Filled by applyUserToNav. -->
            <div class="nav-group p-account" id="krevon-account" style="display:none">
                <div class="p-account-menu" id="krevon-account-menu" role="menu" hidden>
                    <a class="nav-link krevon-split-only" role="menuitem" id="krevon-account-switch" href="/admin" style="display:none"><span class="ico">⚙</span><span id="krevon-account-switch-label">Admin</span></a>
                    <button class="nav-link" type="button" role="menuitem" id="krevon-account-photo"
                            onclick="window.krevonCommon.choosePhoto(event)"><span class="ico">◍</span><span id="krevon-account-photo-label">Add a photo</span></button>
                    <button class="nav-link" type="button" role="menuitem" id="krevon-account-photo-remove" style="display:none"
                            onclick="window.krevonCommon.removePhoto(event)"><span class="ico">✕</span><span>Remove photo</span></button>
                    <input type="file" id="krevon-account-photo-file" accept="image/*" hidden>
                    <a class="nav-link" role="menuitem" href="/static/about.html"><span class="ico">ⓘ</span><span>About Krevon</span></a>
                    <button class="nav-link" type="button" role="menuitem" id="krevon-account-out"
                            onclick="window.krevonCommon.logout(); return false;"><span class="ico">⇥</span><span>Sign out</span></button>
                </div>
                <button class="nav-link p-account-btn" type="button" id="krevon-account-btn"
                        aria-haspopup="menu" aria-expanded="false"
                        onclick="window.krevonCommon.toggleAccountMenu(event)">
                    <span class="p-account-dot" id="krevon-account-dot" aria-hidden="true"></span>
                    <span class="p-account-text"><span id="krevon-account-name"></span><span class="p-account-tier" id="krevon-account-tier"></span></span>
                </button>
            </div>

            <div class="footer">
                <span class="dot" id="p-status-dot"></span>
                <div>
                    <div class="label" id="p-status-label">Krevon</div>
                    <div class="sub" id="p-status-sub">checking…</div>
                </div>
                <!-- About left the nav rows (consolidation 2026-06-11) -->
                <a class="footer-about" href="/static/about.html" title="About Krevon">ⓘ</a>
            </div>
        </aside>
    `;
}

// Highlight the current page in the sidebar. Driven by the page's
// pathname; pages can also set window.Krevon_NAV = 'overrides' etc to
// override (e.g. the Library Metadata page should still highlight
// Library since they share a nav slot). Skipped if no .nav-link
// exists yet (tolerant of pre-paint calls).
// Sub-pages that share a sidebar entry with their parent — when the
// user is on one of these, the sidebar highlights the parent so the
// Manage > Schedule cluster (Grid / Overrides / Sequences /
// Auto-Extend) all light up the same row. Add to this map when a
// page becomes part of a tab-grouped cluster.
const _NAV_PARENT_OF = {
    'lineup':      'schedule',
    'programming': 'schedule',
    'sequences':   'schedule',
    'auto-extend': 'schedule',
    // Scheduling Audit (formerly "Scheduler V2" — V1 is gone, users
    // shouldn't see version numbers): an "Audit" tab in the Schedule
    // cluster.
    'scheduling-audit': 'schedule',
    // Stream Settings cluster: Live TV + PPV pages share one sidebar
    // row; each page's own data-nav still resolves up to it.
    'livetv-settings':     'stream-settings',
    'ppv-stream-settings': 'stream-settings',
    // Curation cluster (2026-06-11): Genres / Tags / Adult share the
    // "Curation" sidebar row.
    'genres': 'curation',
    'tags':   'curation',
    'adult':  'curation',
    // Library Admin cluster: Convert + Commercials are tabs.
    'transcode':   'library',
    'commercials': 'library',
    'incoming':    'library',
    'library-health': 'library',
    // Server cluster (2026-06-11): Health / Users / Features /
    // API Keys / Backups / Logs share the "Server" sidebar row.
    'clients':  'server',
    'users':    'server',
    'features': 'server',
    'api-keys': 'server',
    'backups':  'server',
    'logs':     'server',
    // The Program Guide is reached from the Guide page's button, so
    // it highlights Guide.
    'program_guide': 'program-guide',
    // Music Videos management is a tab inside the Music section.
    'music-videos': 'music',
    // PPV is a tab on the Movies page (2026-06-11).
    'ppv': 'movies',
    // TV Shows admin/watch split (2026-06-11): the Manage tab's page
    // highlights the TV Shows sidebar row.
    'tv-shows-admin': 'tv-shows',
};

function highlightActiveNav() {
    const explicit = window.Krevon_NAV;
    let key = explicit;
    if (!key) {
        const path = location.pathname;
        if (path === '/admin') key = 'admin-home';
        else if (path === '/' || path.endsWith('/index.html')) key = 'home';
        else {
            const m = path.match(/\/static\/([^./?#]+)/);
            if (m) key = m[1].replace(/_/g, '-');
        }
    }
    if (!key) return;
    const sidebarKey = _NAV_PARENT_OF[key] || key;
    document.querySelectorAll('.p-sidebar .nav-link[data-nav]').forEach(el => {
        el.classList.toggle('active', el.getAttribute('data-nav') === sidebarKey);
    });
}

// Sidebar collapse toggle. Persists state across page loads.
function toggleSidebar() {
    const shell = document.querySelector('.app-shell');
    if (!shell) return;
    const collapsed = shell.classList.toggle('sidebar-collapsed');
    try { localStorage.setItem('krevon-sidebar-collapsed', collapsed ? '1' : '0'); } catch (_) {}
    _refreshCollapseBtnLabel();
}

// Mobile hamburger / drawer (≤700px). Separate from the desktop
// click-to-collapse toggle above — that one stores a preference and
// flips between full + icons-only; this one is purely an off-canvas
// drawer that has no persisted state (always closed on page load).
function toggleMobileNav(event) {
    if (event) { event.preventDefault(); event.stopPropagation(); }
    const shell = document.querySelector('.app-shell');
    if (!shell) return;
    shell.classList.toggle('mobile-nav-open');
}
function closeMobileNav() {
    const shell = document.querySelector('.app-shell');
    if (shell) shell.classList.remove('mobile-nav-open');
}
// Close the mobile drawer when any sidebar link is tapped, so you
// land on the page with the drawer already dismissed.
function _wireMobileNavCloseOnLink() {
    document.querySelectorAll('.p-sidebar a.nav-link, .p-sidebar button.nav-link')
        .forEach(el => { el.addEventListener('click', () => closeMobileNav()); });
}
// Esc closes the drawer too. Single global listener (idempotent —
// safe to call multiple times because we use the same fn ref).
function _installMobileNavEscOnce() {
    if (window._krevonMobileNavEscInstalled) return;
    window._krevonMobileNavEscInstalled = true;
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') closeMobileNav();
    });
}
function _applySidebarCollapsed() {
    try {
        const c = localStorage.getItem('krevon-sidebar-collapsed') === '1';
        const shell = document.querySelector('.app-shell');
        if (shell && c) shell.classList.add('sidebar-collapsed');
    } catch (_) {}
    _refreshCollapseBtnLabel();
}
function _refreshCollapseBtnLabel() {
    const btn = document.querySelector('.p-sidebar .collapse-btn');
    if (!btn) return;
    const collapsed = document.querySelector('.app-shell.sidebar-collapsed');
    btn.title = collapsed ? 'Expand sidebar' : 'Collapse sidebar';
    btn.setAttribute('aria-label', btn.title);
}

// Update sidebar footer status (master/player + sync info). Called
// from applyHeadlessNavTweaks once /server-info comes back.
function _updateSidebarFooter(info) {
    const dot   = document.getElementById('p-status-dot');
    const label = document.getElementById('p-status-label');
    const sub   = document.getElementById('p-status-sub');
    if (!label || !sub) return;
    const role = (info && info.role) || 'standalone';
    const name = (info && info.bonjour_name) || (role === 'master' ? 'Server' : role === 'player' ? 'Player' : 'Krevon');
    label.textContent = name;
    // Signed in, the account block at the foot of the menu says which
    // server this is; this block is then not shown (portal.css).
    window.krevonServerName = name;
    try { _drawAccountLine(); } catch (_) { /* no account block on this page */ }
    if (role === 'master')      sub.textContent = 'Server · serving';
    else if (role === 'player') sub.textContent = 'Player · synced';
    else                        sub.textContent = 'Standalone';
    if (dot) dot.style.boxShadow = '0 0 8px rgba(74,222,128,0.55)';
}

// Legacy-grid tab gate (2026-09-25): when the legacy_grid feature is
// OFF, the "Grid (legacy)" tab disappears from every Schedule-cluster
// subnav. The flag is fetched once per page load and applied after
// the page inserts its layout (short retry loop because pages call
// createPageLayout for the HTML string and insert it themselves).
let _featuresPromise = null;
function _getFeatures() {
    if (!_featuresPromise) {
        _featuresPromise = fetch('/system/features')
            .then(r => r.json())
            .then(b => (b && b.features) || {})
            .catch(() => ({}));
    }
    return _featuresPromise;
}
function _applyLegacyGridGate(attempt = 0) {
    _getFeatures().then(f => {
        if (f.legacy_grid !== false) return;
        const link = document.querySelector('.p-subnav a[href*="schedule.html"]');
        if (link) { link.remove(); return; }
        if (attempt < 20) setTimeout(() => _applyLegacyGridGate(attempt + 1), 150);
    });
}

async function createPageLayout(title, content) {
    // Which menu this page wears. Watch has no fleet strip, no library
    // badge and no update notice: those are Admin's.
    const side = pageSide();
    const adminFrame = side !== 'watch';
    // The body says the side too, for anything a page puts outside its frame.
    try { document.body.setAttribute('data-krevon-side', side); } catch (_) {}
    setTimeout(() => _applyLegacyGridGate(), 0);
    const menu = await createMainMenu();
    // Every page that uses createPageLayout also gets the shared
    // modals appended at the end of the body, hidden until their menu
    // item opens them. The sync modal is only used by player boxes,
    // but cheap enough to embed everywhere; the menu item that
    // opens it is hidden on master/standalone via .krevon-player-only.
    const sync = createSharedSyncModal();
    // Same pattern again for the station-backup cleanup modal —
    // master-only menu item, hidden on player boxes by
    // applyHeadlessNavTweaks.
    const cleanBackups = createSharedCleanBackupsModal();
    // Wire the modal handlers once per page load after the layout
    // lands in the DOM. A microtask defer is enough - createPageLayout
    // is called from DOMContentLoaded handlers and returns a string
    // the caller then assigns to document.body.innerHTML.
    setTimeout(wireSharedSyncModal, 0);
    setTimeout(wireSharedCleanBackupsModal, 0);
    // Hide nav items that don't apply on a headless server (no display
    // means Live TV streaming is impossible there). Also reveals
    // .krevon-player-only items when this box is in player mode.
    setTimeout(applyHeadlessNavTweaks, 0);
    setTimeout(highlightActiveNav, 0);
    setTimeout(_applySidebarCollapsed, 0);
    setTimeout(_wireMobileNavCloseOnLink, 0);
    _installMobileNavEscOnce();
    // Re-apply auth → nav after the sidebar is in the DOM. The
    // auto-bootstrap on DOMContentLoaded fires BEFORE pages call
    // createPageLayout (since pages do `document.body.innerHTML = ...`
    // inside their own DOMContentLoaded handler), so the elements
    // we want to toggle don't exist yet at that point. Re-running
    // here picks up the cached user with no extra fetch.
    setTimeout(async () => {
        const u = await fetchCurrentUser();
        applyUserToNav(u);
    }, 0);
    // Pending reconcile count: show a small (N) badge next to
    // "Library Admin" in the sidebar when the scanner queued
    // ambiguous renames for manual review. The reconcile UI itself
    // is an inline section on the Library page. Fail-soft: endpoint
    // may not exist on older deployments.
    if (adminFrame) setTimeout(async () => {
        try {
            const r = await fetch('/library/reconcile/pending');
            if (!r.ok) return;
            const d = await r.json();
            const n = (d && typeof d.count === 'number') ? d.count : (d.pending || []).length;
            if (n > 0) {
                const badge = document.getElementById('nav-library-reconcile-badge');
                if (badge) badge.textContent = `(${n})`;
            }
        } catch (_) { /* fail-soft */ }
    }, 0);
    // A newer Krevon for this server (2026-11-30): admins see a banner on
    // every page until the server runs it, or until they hide it for that
    // version. Servers never update themselves.
    if (adminFrame) setTimeout(_showServerUpdateBanner, 0);
    // v2 sidebar shell. The page-title <h1> + breadcrumb live inside
    // the new layout so unconverted pages don't have to think about
    // it. Pages with their own custom shell can pass an empty title;
    // legacy pages with their own h1 inside `content` get hidden via
    // the .app-shell > .pure-g > h1 CSS rule in portal.css.
    const breadcrumb = title
        ? `<div class="p-breadcrumb"><span class="current">${escapeHtml(title)}</span></div>`
        : '';
    return `
        <div class="app-shell" data-side="${side}">
            ${menu}
            <!-- Mobile drawer backdrop. Invisible by default; shown
                 (and made click-to-close) by portal.css's
                 .mobile-nav-open rule at <=700px viewports.
                 Restores the hamburger pattern reported as
                 regressed 2026-05-18 — the v2 sidebar was collapsing
                 to icons-only at <=1100px with no true mobile
                 hamburger, so phone-width users got an unreadable
                 60px-wide nav strip. -->
            <div class="mobile-nav-backdrop"
                 onclick="window.krevonCommon.closeMobileNav()"
                 aria-hidden="true"></div>
            <main class="p-main" id="main-content">
                <div class="p-header-bar">
                    <button class="mobile-nav-toggle" type="button"
                            aria-label="Open menu"
                            onclick="window.krevonCommon.toggleMobileNav(event)">≡</button>
                    ${breadcrumb}
                </div>
                <div id="krevon-server-update-banner" hidden
                     style="margin:0.6em 1.2em 0; padding:0.7em 1em; border:1px solid var(--p-accent);
                            border-radius:8px; background:var(--p-accent-soft);"></div>
                <div class="p-content">
                    ${content}
                </div>
            </main>
            ${adminFrame ? `<footer class="p-pulse-strip" id="pulse-strip">
                <span class="p-pulse-label">Fleet pulse</span>
                <span class="p-pulse-spacer" id="pulse-hosts">
                    <span class="p-pulse-host" style="opacity:0.5;">…</span>
                </span>
                <a class="p-pulse-link" href="/static/clients.html">Health details →</a>
            </footer>` : ''}
        </div>
        ${sync}
        ${cleanBackups}
    `;
}

// ---------------------------------------------------------------------
// Server update banner (2026-11-30). GET /system/server-update says
// whether the release site has a newer Krevon than this server runs
// (krevon/server_update_check.py). Admins only; "Hide" remembers the
// version in this browser.
// ---------------------------------------------------------------------
async function _showServerUpdateBanner() {
    const el = document.getElementById('krevon-server-update-banner');
    if (!el) return;
    try {
        const u = await fetchCurrentUser();
        if (!u || u.role !== 'admin') return;
        const r = await fetch('/system/server-update');
        if (!r.ok) return;
        const d = await r.json();
        const su = d && d.server_update;
        const a = su && su.available;
        if (!a) return;
        const hideKey = 'krevon.serverUpdate.hidden';
        if (localStorage.getItem(hideKey) === a.version) return;
        const esc = (t) => String(t ?? '').replace(/[&<>"']/g,
            c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
        const notes = a.whats_new
            ? `<details style="margin-top:0.4em;"><summary>What's new</summary>
                 <div style="white-space:pre-wrap; margin-top:0.3em;">${esc(a.whats_new)}</div></details>`
            : '';
        el.innerHTML = `
            <div style="display:flex; gap:1em; align-items:flex-start;">
              <div style="flex:1;">
                <strong>Krevon ${esc(a.version)} is available</strong> &mdash; this server runs ${esc(su.installed)}.
                ${su.install && su.install !== 'docker'
                    ? (su.install === 'mac-app'
                        ? 'To update, download Krevon Server for Mac from <a href="https://krevon.tv" target="_blank" rel="noopener">krevon.tv</a> on the server\'s Mac and replace the app in Applications. Its settings and library stay.'
                        : 'To update, download Krevon Server for Windows from <a href="https://krevon.tv" target="_blank" rel="noopener">krevon.tv</a> on the server\'s PC and run it. Its settings and library stay.')
                    : `To update, run <code>${esc(su.command)}</code> in the server's Krevon folder.`}
                Its TVs and Macs follow that night.
                ${notes}
              </div>
              <button type="button" class="p-btn p-btn-outline" id="krevon-server-update-hide">Hide</button>
            </div>`;
        el.hidden = false;
        document.getElementById('krevon-server-update-hide').addEventListener('click', () => {
            localStorage.setItem(hideKey, a.version);
            el.hidden = true;
        });
    } catch (_) { /* fail-soft: no banner */ }
}

// ---------------------------------------------------------------------
// Pulse strip — fleet health summary at the bottom of every page.
// Pulls /clients (the fleet snapshot) and renders a per-host dot
// (green = recently seen, amber = late, red = unreachable). Re-runs
// every 30s so the strip stays current without flooding the backend.
// ---------------------------------------------------------------------
async function refreshPulseStrip() {
    const hostsEl = document.getElementById('pulse-hosts');
    if (!hostsEl) return;
    let masterOk = true;
    let players = [];
    try {
        const res = await window.krevonApi.get('system/clients');
        players = (res && res.players) || [];
    } catch (_) {
        masterOk = false;
    }
    // Map fleet_monitor's health labels onto our pulse-strip classes.
    // green → ok, yellow → warn, anything else → bad.
    const healthCls = (h) => h === 'green' ? 'ok' : (h === 'yellow' ? 'warn' : 'bad');
    const dots = [];
    // Master is implicit — if /system/clients answered, master is up.
    dots.push(`<span class="p-pulse-host ${masterOk ? 'ok' : 'bad'}">
        <span class="p-pill-dot"></span>
        <span><strong>master</strong></span>
    </span>`);
    for (const p of players) {
        const cls = healthCls(p.health);
        const name = p.name || p.ip || 'unknown';
        const role = p.role && p.role !== 'unknown' ? ` ${p.role}` : '';
        dots.push(`<span class="p-pulse-host ${cls}">
            <span class="p-pill-dot"></span>
            <span><strong>${escapeHtml(name)}</strong>${escapeHtml(role)}</span>
        </span>`);
    }
    hostsEl.innerHTML = dots.join('') + '<span style="flex:1;"></span>';
}

function escapeHtml(s) {
    if (s == null) return '';
    return String(s)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// ---------------------------------------------------------------------
// Portal-wide persistent toast / banner system.
//
// Every page that surfaces transient "Saved", "Deleted", "Failed"
// banners routes through krevonToast(). Per design (2026-05-12): these
// must NOT auto-hide — they sit until the user dismisses them with the
// X button or navigates to another page. Auto-hide timers were
// disappearing notifications before the user had a chance to read or
// act on them.
//
// Each toast stacks below the previous one in a fixed top-right host
// (auto-created on first call). kind ∈ {'success','error','info'};
// defaults to 'success'. Returns the toast element so callers can
// programmatically dismiss if needed.
//
// Page-local toast() functions across the portal (tags.html,
// controllers.html, ppv_movies.html, station_editor.html showSuccess,
// etc) all delegate here so the look + persistence behavior is
// consistent everywhere.
// ---------------------------------------------------------------------
window.krevonToast = function (msg, opts = {}) {
    if (msg == null) return null;
    // opts can be a string (kind) for back-compat with older toast()
    // call signatures, or an object {kind, detail, error}.
    let kind = 'success';
    let detail = null;
    if (typeof opts === 'string') {
        kind = opts;
    } else if (opts && typeof opts === 'object') {
        if (opts.error) kind = 'error';
        else if (opts.kind) kind = opts.kind;
        detail = opts.detail || null;
    }

    let host = document.getElementById('krevon-toast-host');
    if (!host) {
        host = document.createElement('div');
        host.id = 'krevon-toast-host';
        host.className = 'krevon-toast-host';
        document.body.appendChild(host);
    }

    const el = document.createElement('div');
    el.className = `krevon-toast krevon-toast-${kind}`;
    const body = document.createElement('div');
    body.className = 'krevon-toast-body';
    body.textContent = String(msg);
    el.appendChild(body);

    if (detail) {
        const pre = document.createElement('pre');
        pre.className = 'krevon-toast-detail';
        pre.textContent = typeof detail === 'string'
            ? detail
            : JSON.stringify(detail, null, 2);
        el.appendChild(pre);
    }

    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'krevon-toast-close';
    close.setAttribute('aria-label', 'Dismiss');
    close.textContent = '×';
    close.addEventListener('click', () => el.remove());
    el.appendChild(close);

    host.appendChild(el);
    return el;
};

// Convenience aliases — call sites that already use these names get
// promoted to the persistent version without per-page edits.
window.showToast = window.krevonToast;

// Auto-start the pulse poller after createPageLayout has run.
(function () {
    let started = false;
    function tryStart() {
        if (started) return;
        if (!document.getElementById('pulse-hosts')) return;
        started = true;
        refreshPulseStrip();
        setInterval(refreshPulseStrip, 30000);
    }
    document.addEventListener('DOMContentLoaded', tryStart);
    // Also poll briefly because pages call createPageLayout AFTER
    // DOMContentLoaded fires (their handler is what calls it).
    let tries = 0;
    const iv = setInterval(() => {
        tries += 1;
        if (started || tries > 40) { clearInterval(iv); return; }
        tryStart();
    }, 250);
})();

// ---------------------------------------------------------------------
// Headless mode adjustments — hide nav items that don't make sense
// on a server with no display (e.g. Live TV which captures the screen).
// ---------------------------------------------------------------------

// Synchronously apply the body role class from a sessionStorage
// cache. Fires at module load (before any DOMContentLoaded handler)
// so the role-aware CSS rules in default.css (.krevon-master-only,
// .krevon-livetv-nav, etc) take effect BEFORE the menu paints —
// eliminating the visible flash where LiveTV briefly shows on
// master pages while applyHeadlessNavTweaks waits for /server-info.
//
// First-ever page load has nothing cached, so the CSS rule won't
// fire that one time; applyHeadlessNavTweaks (below) catches it
// and writes the cache for next time.
(function _applyCachedRoleClass() {
    try {
        const cached = sessionStorage.getItem('krevon-server-role');
        if (cached && document.body) {
            document.body.classList.add(`krevon-role-${cached}`);
        }
    } catch (_) { /* private mode etc. — non-fatal */ }
})();

async function applyHeadlessNavTweaks() {
    // Paint footer + nav from sessionStorage cache BEFORE the network
    // roundtrip. Skips the visible "checking…" flash on every page
    // load. Same pattern as _applyCachedRoleClass for the body class.
    try {
        const cachedJson = sessionStorage.getItem('krevon-server-info');
        if (cachedJson) {
            const cached = JSON.parse(cachedJson);
            try { _updateSidebarFooter(cached); } catch (_) {}
        }
    } catch (_) { /* private mode etc. — non-fatal */ }

    try {
        const info = await window.krevonApi.get('stations/server-info');
        // Update the sidebar footer status block with role + name
        // (overwrites the cached paint above with fresh data).
        try { _updateSidebarFooter(info); } catch (_) {}
        // Cache the full info payload for synchronous footer paint on
        // the NEXT page load (avoids the "checking…" flash). Also
        // cache the role separately for _applyCachedRoleClass which
        // runs even earlier (before this function fires).
        try {
            sessionStorage.setItem('krevon-server-info', JSON.stringify(info || {}));
            const role = (info && info.role) || 'standalone';
            sessionStorage.setItem('krevon-server-role', role);
            window.krevonRole = role;
            // Re-apply nav now that role is known — covers the case
            // where applyUserToNav ran first (anonymous on a player)
            // and would have hidden Watch TV / Remote / etc by default.
            // With role=player + no user, applyUserToNav now treats
            // anonymous as full-nav.
            try { applyUserToNav(_krevonUserCache); } catch (_) {}
        } catch (_) { /* ignore */ }
        // Watch TV link is now shown on every portal regardless of
        // role. Pre-2026-05-13 it was hidden on master because the
        // master had no consumer surface — admins managed
        // stations/schedule there, not watched. With the master now
        // publicly reachable over HTTPS, clicking Watch TV from the
        // admin portal IS a valid flow ("let me actually see what
        // the station I just edited looks like on TV"). System →
        // Live TV settings is still there for the broadcaster
        // configuration; this is just the viewer.
        // Set a body-level role class so CSS can hide/show ANY element
        // marked .krevon-master-only or .krevon-player-only — including
        // dynamically rendered ones (movie card edit buttons, etc.)
        // that are added AFTER this function runs. CSS-based hiding
        // sidesteps the per-item querySelectorAll race that would
        // otherwise miss late-rendered content.
        const role = (info && info.role) || 'standalone';
        document.body.classList.add(`krevon-role-${role}`);
        // The side was chosen before the role was known on a first visit:
        // a TV box wears one menu.
        const shell = document.querySelector('.app-shell');
        if (shell && role === 'player') {
            shell.setAttribute('data-side', 'box');
            document.body.setAttribute('data-krevon-side', 'box');
        }
        // Show items marked .krevon-player-only only when this box is
        // running as role=player. They're inline-styled display:none
        // by default so non-player boxes never see them.
        if (role === 'player') {
            document.querySelectorAll('.krevon-player-only').forEach(el => {
                el.style.display = '';
            });
        }
        // Mirror image: hide .krevon-master-only items on player boxes
        // since their UI would call admin endpoints that 403 on the
        // player. Standalone behaves as master here (it's not gated
        // by require_master). Done both via inline style (for static
        // menu items rendered at page load) AND via the body-role CSS
        // rule (for dynamic content that comes later).
        if (role === 'player') {
            document.querySelectorAll('.krevon-master-only').forEach(el => {
                el.style.display = 'none';
            });
        }
        // Watch Live TV is the server's (its broadcaster): not on a TV's
        // own portal (2026-12-06). A body-role CSS rule too, as
        // the signed-in nav pass may show it again.
        if (role === 'player') {
            document.querySelectorAll('.krevon-watchtv-nav').forEach(el => {
                el.style.display = 'none';
            });
        }
    } catch (_) {
        // server-info endpoint missing or failed — leave nav alone
    }

    // Master-side feature toggles. Hide nav items whose feature is
    // disabled (PPV / Music / Games entries in the Media group).
    // Failure here is non-fatal: nav stays as-is, user just sees
    // links to features that don't render anything useful — not the
    // end of the world. Cached in sessionStorage to avoid the flash
    // on every page load.
    try {
        let features = null;
        try {
            const cached = sessionStorage.getItem('krevon-features');
            if (cached) features = JSON.parse(cached);
        } catch (_) { /* private mode */ }
        // Apply cached state synchronously, then refresh from network.
        if (features) {
            window.krevonFeatures = features;
            _applyFeatureNavHiding(features);
        }
        const fresh = await window.krevonApi.get('system/features');
        if (fresh && fresh.features) {
            window.krevonFeatures = fresh.features;
            _applyFeatureNavHiding(fresh.features);
            try { sessionStorage.setItem('krevon-features', JSON.stringify(fresh.features)); } catch (_) {}
            try { window.dispatchEvent(new CustomEvent('krevon-features-loaded', { detail: fresh.features })); } catch (_) {}
        }
    } catch (_) { /* features endpoint missing or failed — leave nav alone */ }
}

window._applyFeatureNavHiding = _applyFeatureNavHiding;
function _applyFeatureNavHiding(features) {
    // Each nav link with `data-feature="<name>"` gets hidden when
    // features[name] === false. The link stays in the DOM (cheap to
    // re-show on the next page load if the user re-enables the
    // feature) — just style display:none.
    // p-subnav tabs gate the same way (e.g. the PPV tab on Movies).
    // Sections of a page tagged data-feature (the Home page's game rentals)
    // go the same way.
    // Adult channels switched off: their page's links go (they are also
    // hidden by permission, so they are only ever hidden here, never shown).
    if (features && features.adult !== true) {
        document.querySelectorAll('a[href="/static/adult.html"]').forEach(el => { el.style.display = 'none'; });
    }
    document.querySelectorAll('.nav-link[data-feature], .p-subnav-link[data-feature], .p-rail-section[data-feature]').forEach(el => {
        const name = el.getAttribute('data-feature');
        if (features && features[name] === false) {
            el.style.display = 'none';
        } else {
            el.style.display = '';
        }
    });
    // The Movies sidebar row lands on the PPV-rentals tab by default, but PPV is
    // a feature-gated channel — with PPV off, that tab is hidden, so a hardcoded
    // landing would point the row at a tab that no longer renders. Resolve the
    // destination from the flag instead (PPV on → ppv_movies, PPV off → the
    // library Movies page) so the row stays visible (we always have Movies) but
    // never lands on a disabled tab. The PPV subnav tab itself is hidden by the
    // data-feature loop above, so the cluster stays coherent. (2026-06-29.)
    // (Both Movies rows: Watch's, and Admin's, which opens the page as
    // Admin's with ?side=admin.)
    // Watch's row is the Movies hub whichever way PPV is (movies.html,
    // 2026-12-16: renting is in the hub). A TV box's own portal has no
    // hub and keeps the two pages.
    if (features) {
        const box = pageSide() === 'box';
        document.querySelectorAll('.nav-link[data-nav="movies"]').forEach(link => {
            const page = features.ppv === false ? '/static/movies.html' : '/static/ppv_movies.html';
            const admins = (link.getAttribute('href') || '').includes('side=admin');
            link.setAttribute('href', admins ? page + '?side=admin' : (box ? page : '/static/movies.html'));
        });
    }
    window.krevonFeaturesSeen = features || null;
    _oneMoviesPageOnWatch();
}

// On Watch, Movies is one place: the Movies hub (movies.html), which rents
// where the household has PPV on and plays where it doesn't (2026-12-16;
// it was the rental page with PPV on). The rental page and the tabs
// between the two are Admin's; someone on Watch who lands on the rental
// page (an old link) is taken to the hub. Runs when the switches are
// known and again when the person is, whichever comes second.
function _oneMoviesPageOnWatch() {
    if (!window.krevonFeaturesSeen || pageSide() !== 'watch') return;
    if (location.pathname === '/static/ppv_movies.html') location.replace('/static/movies.html');
}

// Wiring is idempotent: if the page has already been wired, we no-op.
// ---------------------------------------------------------------------
// Shared sync-from-master modal: HTML + handlers
//
// Appears only on player boxes (menu item is .krevon-player-only). Lets
// the user trigger an on-demand DB sync from the master without
// SSHing in or waiting for the next hourly cron run. Cron remains the
// safety net for unattended sync.
// ---------------------------------------------------------------------

function createSharedSyncModal() {
    return `
        <div id="krevon-sync-modal" class="krevon-modal-overlay" role="dialog" aria-modal="true" aria-labelledby="krevon-sync-modal-title">
            <div class="krevon-modal-card">
                <h3 id="krevon-sync-modal-title">Sync from Server</h3>
                <p>Pull the latest schedules, station configs, and PPV credit state from the Krevon server. The current channel keeps playing — new schedule data takes effect on the next channel change or end of show.</p>
                <div id="krevon-sync-status-block" style="background:rgba(0,0,0,0.15);padding:0.6em 0.8em;border-radius:6px;font-family:monospace;font-size:0.92em;line-height:1.5;margin:1em 0;">
                    <div>Last synced: <span id="krevon-sync-last">checking…</span></div>
                    <div>Server: <span id="krevon-sync-master">—</span></div>
                </div>
                <div id="krevon-sync-result" class="krevon-modal-error"></div>
                <div class="krevon-modal-actions">
                    <button type="button" id="krevon-sync-close-btn">Close</button>
                    <button type="button" id="krevon-sync-go-btn" class="primary">Sync Now</button>
                </div>
            </div>
        </div>
    `;
}

function openSyncModal(event) {
    if (event) {
        event.preventDefault();
        event.stopPropagation();
    }
    const modal = document.getElementById('krevon-sync-modal');
    const result = document.getElementById('krevon-sync-result');
    const goBtn = document.getElementById('krevon-sync-go-btn');
    if (!modal || !goBtn) return;

    if (result) result.textContent = '';
    goBtn.disabled = false;
    goBtn.textContent = 'Sync Now';
    modal.classList.add('visible');

    // Fire-and-forget refresh of the status block so the user sees
    // an accurate "last synced X minutes ago" before deciding.
    refreshSyncStatusBlock();
}

function closeSyncModal() {
    const modal = document.getElementById('krevon-sync-modal');
    if (modal) modal.classList.remove('visible');
}

function _formatRelTime(secondsAgo) {
    if (secondsAgo == null || isNaN(secondsAgo)) return 'unknown';
    if (secondsAgo < 0) secondsAgo = 0;
    if (secondsAgo < 60) return `${Math.round(secondsAgo)}s ago`;
    if (secondsAgo < 3600) return `${Math.round(secondsAgo / 60)}m ago`;
    if (secondsAgo < 86400) return `${Math.round(secondsAgo / 3600)}h ago`;
    return `${Math.round(secondsAgo / 86400)}d ago`;
}

async function refreshSyncStatusBlock() {
    const lastEl = document.getElementById('krevon-sync-last');
    const masterEl = document.getElementById('krevon-sync-master');
    if (!lastEl || !masterEl) return;
    try {
        const s = await window.krevonApi.get('system/sync-status');
        if (s.local_db_mtime) {
            const ageSec = (Date.now() / 1000) - s.local_db_mtime;
            lastEl.textContent = `${_formatRelTime(ageSec)} (${s.local_db_iso})`;
        } else {
            lastEl.textContent = 'never';
        }
        masterEl.textContent = s.master_url || '(not configured)';
    } catch (e) {
        lastEl.textContent = 'unknown';
        masterEl.textContent = `error: ${e.message || e}`;
    }
}

async function runSync() {
    const goBtn = document.getElementById('krevon-sync-go-btn');
    const result = document.getElementById('krevon-sync-result');
    if (!goBtn) return;

    goBtn.disabled = true;
    goBtn.textContent = 'Syncing…';
    if (result) {
        result.style.color = '';
        result.textContent = 'Talking to server, copying DB, verifying integrity…';
    }

    try {
        const resp = await window.krevonApi.post('system/sync-from-master', {});
        if (!resp.ok) {
            if (result) {
                result.style.color = '#fca5a5';
                result.textContent = `Sync failed at "${resp.stage || '?'}": ${resp.error || 'unknown error'}`;
            }
            goBtn.disabled = false;
            goBtn.textContent = 'Try Again';
            return;
        }
        // Success — show summary and refresh the "last synced" line.
        const sizeMb = (resp.db_bytes / 1024 / 1024).toFixed(2);
        const ms = resp.duration_ms || '?';
        const reload = resp.reloaded ? 'reload pushed' : 'reload skipped';
        let extra = '';
        // If master needed >1 settle iteration, surface that — it
        // means there were active writes and the sync waited for
        // them to commit before copying. This is the signal the
        // user wants to see when they sync right after hitting
        // "Generate Day" on master.
        if (resp.master_settle_iterations && resp.master_settle_iterations > 1) {
            extra = ` · server settled in ${resp.master_settle_total_ms}ms (${resp.master_settle_iterations} iters)`;
        }
        if (result) {
            result.style.color = '#86efac';
            result.textContent = `Synced ${sizeMb} MB in ${ms} ms · integrity ok · ${reload}${extra}`;
        }
        goBtn.disabled = false;
        goBtn.textContent = 'Sync Again';
        refreshSyncStatusBlock();
    } catch (e) {
        // Distinguish rate-limit (429) and concurrent-call (409) from
        // real errors — those are recoverable just by waiting, not
        // failures the user needs to act on.
        const detail = e.detail || e.message || String(e);
        const isRateLimit = /Last sync ran|rate-limited|Try again in/i.test(detail);
        const isConcurrent = /already in progress/i.test(detail);
        if (result) {
            if (isRateLimit) {
                result.style.color = '#ff9357';   // amber, not red
                result.textContent = detail;
            } else if (isConcurrent) {
                result.style.color = '#ff9357';
                result.textContent = detail;
            } else {
                result.style.color = '#fca5a5';
                result.textContent = `Request failed: ${detail}`;
            }
        }
        goBtn.disabled = false;
        goBtn.textContent = 'Try Again';
    }
}

function wireSharedSyncModal() {
    const goBtn = document.getElementById('krevon-sync-go-btn');
    const closeBtn = document.getElementById('krevon-sync-close-btn');
    const modal = document.getElementById('krevon-sync-modal');
    if (!goBtn || !closeBtn || !modal) return;
    if (modal.dataset.krevonSyncWired === '1') return;
    modal.dataset.krevonSyncWired = '1';

    goBtn.addEventListener('click', runSync);
    closeBtn.addEventListener('click', closeSyncModal);
    modal.addEventListener('click', function (e) {
        if (e.target === modal) closeSyncModal();
    });
    document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape' && modal.classList.contains('visible')) {
            closeSyncModal();
        }
    });
}


// (duplicate escapeHtml removed 2026-06-10 — the canonical definition
// lives earlier in this file; two identical top-level declarations
// invited silent drift if one was ever edited.)

// Expired-session helper for pages with their own fetch helpers (the
// krevonApi client has the same logic built in): call with a response
// status; on the first 401 it bounces to login with a return path.
let _krevonAuthRedirecting = false;
function krevonAuthRedirect(status) {
    if (status !== 401 || _krevonAuthRedirecting) return;
    if (location.pathname.includes('login')) return;
    _krevonAuthRedirecting = true;
    const next = encodeURIComponent(
        location.pathname + location.search + location.hash);
    location.href = `/static/login.html?next=${next}`;
}
window.krevonAuthRedirect = krevonAuthRedirect;


// ---------------------------------------------------------------------
// Shared Clean Station Backups modal
//
// Lists every confs/<station>.json.bak file (created on every save and
// every delete in the station editor) and lets the user delete them
// in one click. Master/standalone only — players don't write to confs/.
// ---------------------------------------------------------------------

function createSharedCleanBackupsModal() {
    return `
        <div id="krevon-cleanbak-modal" class="krevon-modal-overlay" role="dialog" aria-modal="true" aria-labelledby="krevon-cleanbak-modal-title">
            <div class="krevon-modal-card" style="min-width:30em;">
                <h3 id="krevon-cleanbak-modal-title">Clean Station Config Backups</h3>
                <p>Every time you save or delete a station, Krevon writes a <code>.bak</code> copy of the previous config to <code>confs/</code>. They accumulate forever. Delete them once you're confident your edits are good.</p>
                <div id="krevon-cleanbak-list" style="background:rgba(0,0,0,0.15);padding:0.6em 0.8em;border-radius:6px;font-family:monospace;font-size:0.9em;line-height:1.5;margin:1em 0;max-height:14em;overflow:auto;">
                    Loading…
                </div>
                <div id="krevon-cleanbak-result" class="krevon-modal-error"></div>
                <div class="krevon-modal-actions">
                    <button type="button" id="krevon-cleanbak-close-btn">Close</button>
                    <button type="button" id="krevon-cleanbak-go-btn" class="danger" disabled>Delete All</button>
                </div>
            </div>
        </div>
    `;
}

function openCleanBackupsModal(event) {
    if (event) {
        event.preventDefault();
        event.stopPropagation();
    }
    const modal = document.getElementById('krevon-cleanbak-modal');
    const result = document.getElementById('krevon-cleanbak-result');
    const goBtn = document.getElementById('krevon-cleanbak-go-btn');
    if (!modal || !goBtn) return;

    if (result) result.textContent = '';
    goBtn.disabled = true;
    goBtn.textContent = 'Delete All';
    modal.classList.add('visible');

    refreshCleanBackupsList();
}

function closeCleanBackupsModal() {
    const modal = document.getElementById('krevon-cleanbak-modal');
    if (modal) modal.classList.remove('visible');
}

async function refreshCleanBackupsList() {
    const listEl = document.getElementById('krevon-cleanbak-list');
    const goBtn = document.getElementById('krevon-cleanbak-go-btn');
    if (!listEl) return;
    try {
        const r = await window.krevonApi.get('system/station-backups');
        const files = r.files || [];
        if (files.length === 0) {
            listEl.innerHTML = '<em>No .bak files in confs/. Nothing to clean.</em>';
            if (goBtn) {
                goBtn.disabled = true;
                goBtn.textContent = 'Nothing to Delete';
            }
            return;
        }
        const totalKb = (r.total_bytes / 1024).toFixed(1);
        const rows = files.map(f => {
            const sizeKb = (f.size_bytes / 1024).toFixed(1);
            return `<div>${escapeHtml(f.name)} <span style="opacity:0.6;">${sizeKb} KB · ${escapeHtml(f.iso)}</span></div>`;
        }).join('');
        listEl.innerHTML = `<div style="margin-bottom:0.5em;opacity:0.85;">${files.length} file${files.length === 1 ? '' : 's'} · ${totalKb} KB total</div>${rows}`;
        if (goBtn) {
            goBtn.disabled = false;
            goBtn.textContent = `Delete All ${files.length}`;
        }
    } catch (e) {
        listEl.innerHTML = `<span style="color:#fca5a5;">Failed to list: ${escapeHtml(e.message || String(e))}</span>`;
    }
}

async function runCleanBackups() {
    const goBtn = document.getElementById('krevon-cleanbak-go-btn');
    const result = document.getElementById('krevon-cleanbak-result');
    if (!goBtn) return;

    goBtn.disabled = true;
    goBtn.textContent = 'Deleting…';
    if (result) {
        result.style.color = '';
        result.textContent = '';
    }

    try {
        const resp = await window.krevonApi.delete('system/station-backups');
        const freedKb = (resp.freed_bytes / 1024).toFixed(1);
        if (result) {
            if (resp.errors && resp.errors.length) {
                result.style.color = '#ff9357';
                result.textContent = `Deleted ${resp.deleted_count} file${resp.deleted_count === 1 ? '' : 's'} (${freedKb} KB freed). ${resp.errors.length} failed: ${resp.errors.map(e => e.name).join(', ')}`;
            } else {
                result.style.color = '#86efac';
                result.textContent = `Deleted ${resp.deleted_count} file${resp.deleted_count === 1 ? '' : 's'}, freed ${freedKb} KB.`;
            }
        }
        refreshCleanBackupsList();
    } catch (e) {
        if (result) {
            result.style.color = '#fca5a5';
            result.textContent = `Delete failed: ${e.detail || e.message || String(e)}`;
        }
        goBtn.disabled = false;
        goBtn.textContent = 'Try Again';
    }
}

function wireSharedCleanBackupsModal() {
    const goBtn = document.getElementById('krevon-cleanbak-go-btn');
    const closeBtn = document.getElementById('krevon-cleanbak-close-btn');
    const modal = document.getElementById('krevon-cleanbak-modal');
    if (!goBtn || !closeBtn || !modal) return;
    if (modal.dataset.krevonCleanbakWired === '1') return;
    modal.dataset.krevonCleanbakWired = '1';

    goBtn.addEventListener('click', runCleanBackups);
    closeBtn.addEventListener('click', closeCleanBackupsModal);
    modal.addEventListener('click', function (e) {
        if (e.target === modal) closeCleanBackupsModal();
    });
    document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape' && modal.classList.contains('visible')) {
            closeCleanBackupsModal();
        }
    });
}


function createLogDisplay() {
    // Modern progress panel — replaces the old terminal-style <pre>.
    // Status pill in the header, an indeterminate animated bar that
    // only animates while data-status="running", and a feed of
    // activity rows (one per log line) instead of monospace text.
    // Consumers should use setLogContent() rather than writing to
    // `#log-content`.textContent directly so line-row rendering +
    // auto-scroll work correctly.
    return `
        <div id="log-frame" class="progress-panel" data-status="idle" style="display:none;">
            <div class="progress-panel-bar" aria-hidden="true"><span></span></div>
            <div class="progress-panel-header">
                <span class="progress-panel-status-dot" aria-hidden="true"></span>
                <h2 id="log-header-text" class="progress-panel-title">Working…</h2>
                <span class="progress-panel-spacer"></span>
                <button id="log-dismiss" class="p-btn p-btn-outline p-btn-sm">Dismiss</button>
            </div>
            <div id="log-content" class="progress-panel-feed" role="log" aria-live="polite"></div>
        </div>
    `;
}

// Render activity-feed rows from a multi-line log string. Each
// non-empty line becomes a row; the most recent gets `.is-current`
// styling. Auto-scrolls to bottom. opts.status (∈ running|done|error|idle)
// reflects on the enclosing frame's data-status to drive the animated
// bar + status-dot color.
function setLogContent(elem, text, opts) {
    if (!elem) return;
    const status = opts && opts.status;
    const statusTitle = opts && opts.statusTitle;
    // Walk up to the panel frame to set data-status / title.
    let frame = elem.closest ? elem.closest('.progress-panel') : null;
    if (!frame && elem.parentElement) frame = elem.parentElement.closest('.progress-panel');
    if (frame && status) frame.setAttribute('data-status', status);
    if (frame && statusTitle) {
        const titleEl = frame.querySelector('.progress-panel-title');
        if (titleEl) titleEl.textContent = statusTitle;
    }

    const raw = (text == null) ? '' : String(text);
    const lines = raw.replace(/\s+$/, '').split('\n').filter(l => l.length > 0);
    if (lines.length === 0) {
        elem.innerHTML = '';
        return;
    }
    const esc = (s) => s.replace(/[&<>"']/g, ch => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
    const lastIdx = lines.length - 1;
    elem.innerHTML = lines.map((line, i) => {
        const cls = (i === lastIdx) ? 'progress-panel-row is-current' : 'progress-panel-row';
        return `<div class="${cls}">${esc(line)}</div>`;
    }).join('');
    // Auto-scroll to bottom so the latest activity is visible.
    elem.scrollTop = elem.scrollHeight;
}

// ---------------------------------------------------------------------
// Station and schedule data for the Guide, the Schedule page and the
// on-TV pages. A failed request resolves to an empty value (no stations,
// no blocks, no summary) so callers can render "nothing yet" directly.
// ---------------------------------------------------------------------
async function _getQuietly(path, pick, emptyValue) {
    try {
        return pick(await window.krevonApi.get(path));
    } catch (_) {
        return emptyValue;
    }
}

// Every station with the start and end of its schedule.
function fetchStationSummary() {
    return _getQuietly('summary', (r) => r.summary_data || [], []);
}

// First and last scheduled time of one station.
function fetchScheduleSummary(networkId) {
    return _getQuietly(`summary/schedules/${encodeURIComponent(networkId)}`, (r) => r, null);
}

// One station's programme blocks, optionally limited to [start, end).
function fetchSchedule(networkId, start, end) {
    const query = [['start', start], ['end', end]]
        .filter(([, v]) => v)
        .map(([k, v]) => `${k}=${encodeURIComponent(v)}`)
        .join('&');
    const path = `schedules/${encodeURIComponent(networkId)}` + (query ? `?${query}` : '');
    return _getQuietly(path, (r) => r.schedule_blocks || [], []);
}

// The station overview table at the top of the Schedule page. Station
// names and times come from configuration, so every value is escaped.
function renderSummaryTable(stations) {
    if (!stations.length) return '<p>No stations found.</p>';
    const shown = (when) => {
        if (when === null || when === undefined) return 'N/A';
        return (typeof when === 'string' && when.length > 10) ? when.replace('T', ' ') : when;
    };
    const body = stations.map((station) => {
        const span = station.schedule_summary || {};
        return '<tr>'
            + `<td data-label='Network'><strong>${escapeHtml(station.network_name || 'N/A')}</strong></td>`
            + `<td data-label='Schedule Start'>${escapeHtml(shown(span.start))}</td>`
            + `<td data-label='Schedule End'>${escapeHtml(shown(span.end))}</td>`
            + '</tr>';
    }).join('');
    return '<table class="pure-table pure-table-horizontal" style="width:100%;margin-top:1em;">'
        + '<thead><tr><th>Network</th><th>Schedule Start</th><th>Schedule End</th></tr></thead>'
        + `<tbody>${body}</tbody></table>`;
}

// ---------------------------------------------------------------------
// Shared banner — every page that wants to surface a one-line
// success/warning/error/info message uses this. Six pages used to
// roll their own showBanner with three different visual styles
// (some hardcoding hex colors); this single helper renders via the
// `.p-alert*` classes from portal.css so the look is identical
// everywhere. Auto-inserts a host element above `.p-content` if the
// page doesn't already have a `<div id="banner">` of its own
// (legacy pages keep working without changes).
// ---------------------------------------------------------------------

const _BANNER_AUTO_DISMISS_MS = 6000;
let _bannerAutoDismissTimer = null;

function _ensureBannerHost() {
    let el = document.getElementById('banner');
    if (el) return el;
    // Auto-inject above .p-content. Falls back to body if the layout
    // shell isn't present (e.g. setup wizard pre-shell).
    const anchor = document.querySelector('.p-content') || document.body;
    if (!anchor) return null;
    el = document.createElement('div');
    el.id = 'banner';
    el.style.display = 'none';
    if (anchor.classList && anchor.classList.contains('p-content')) {
        anchor.insertBefore(el, anchor.firstChild);
    } else {
        anchor.appendChild(el);
    }
    return el;
}

function showBanner(msg, kind) {
    const el = _ensureBannerHost();
    if (!el) return;
    const cls = ({
        'success': 'p-alert p-alert-success',
        'error':   'p-alert p-alert-error',
        'warning': 'p-alert p-alert-warning',
        'info':    'p-alert p-alert-info',
    })[kind] || 'p-alert p-alert-info';
    el.className = cls;
    el.textContent = msg;
    el.style.display = '';
    if (_bannerAutoDismissTimer) {
        clearTimeout(_bannerAutoDismissTimer);
        _bannerAutoDismissTimer = null;
    }
    // Warnings and errors stay until the next action replaces them or
    // the user navigates away — they carry information the user MUST
    // read. Success/info auto-dismiss because they're just confirming
    // the expected outcome.
    if (kind !== 'warning' && kind !== 'error') {
        _bannerAutoDismissTimer = setTimeout(() => {
            el.style.display = 'none';
        }, _BANNER_AUTO_DISMISS_MS);
    }
}

// withButtonBusy: standard wrapper for any onclick handler that calls
// the server. Disables the button + swaps its visible label to a
// "doing it" message for the duration of the async work, defends
// against double-clicks, and restores the button on completion
// (success or error) so the user can do the action again.
//
// Usage:
//   await window.krevonCommon.withButtonBusy(btn, 'Deleting…', async () => {
//       await fetch('/api/...', {method:'DELETE'});
//       await reloadList();
//   });
//
// Options:
//   { keepDisabledOnSuccess: true }
//     Leave the button disabled after a successful run. Useful when
//     the caller re-renders the surrounding DOM (so the button node
//     is being thrown away anyway) — keeps the visual locked while
//     the redraw happens. Errors still restore.
//
// btn may be null/undefined — the helper still runs the work, just
// without UI feedback. Useful for code paths shared between UI clicks
// and programmatic calls.
async function withButtonBusy(btn, busyText, asyncFn, opts) {
    if (btn && btn.disabled) {
        // Already in flight — silently no-op so a double-click doesn't
        // queue a second pass.
        return undefined;
    }
    const keepDisabled = !!(opts && opts.keepDisabledOnSuccess);
    const orig = btn ? btn.textContent : null;
    const origOpacity = btn ? btn.style.opacity : null;
    const origCursor = btn ? btn.style.cursor : null;
    const restore = () => {
        if (!btn) return;
        btn.disabled = false;
        if (orig !== null) btn.textContent = orig;
        btn.style.opacity = origOpacity || '';
        btn.style.cursor = origCursor || '';
    };
    if (btn) {
        btn.disabled = true;
        if (busyText) btn.textContent = busyText;
        btn.style.opacity = '0.6';
        btn.style.cursor = 'not-allowed';
    }
    try {
        const result = await asyncFn();
        if (!keepDisabled) restore();
        return result;
    } catch (err) {
        // Always restore on error so the user can retry.
        restore();
        throw err;
    }
}

function hideBanner() {
    if (_bannerAutoDismissTimer) {
        clearTimeout(_bannerAutoDismissTimer);
        _bannerAutoDismissTimer = null;
    }
    const el = document.getElementById('banner');
    if (el) el.style.display = 'none';
}

// Legacy callers expect `window.showBanner(msg, kind)` directly; keep
// that working too so individual pages don't all need to switch to
// the namespaced form on the same commit.
window.showBanner = showBanner;
window.hideBanner = hideBanner;

// ---------------------------------------------------------------------
// Re-entry guard for save buttons.
//
// Slow saves (especially ones that upload a logo / poster) take long
// enough that an impatient user click-spams the Save button. Without
// a guard, each click fires a separate POST/PUT — they queue up and
// thrash the server. Pages used to roll their own _saveInFlight
// flag; this helper centralizes the pattern so every save button
// handles double-clicks the same way.
//
// Usage in a save handler:
//
//   await window.krevonCommon.guardedSave('btnSave', async (btn) => {
//       const body = collectForm();
//       await fetch('/foo', {method: 'PUT', body});
//   });
//
// The button is disabled + labeled "Saving…" while the worker runs;
// label restores afterward regardless of success/failure. Re-entry
// is blocked at the JS level too in case some other path tries to
// re-fire the worker before the click event ungates.
// ---------------------------------------------------------------------

const _guardedSaveInFlight = new WeakSet();

async function guardedSave(buttonOrId, worker, opts) {
    const btn = typeof buttonOrId === 'string'
        ? document.getElementById(buttonOrId)
        : buttonOrId;
    if (!btn) {
        // No button to gate against — still run the worker, but don't
        // protect against re-entry. Unusual; log so the caller notices.
        console.warn('guardedSave: button not found —', buttonOrId);
        return await worker(null);
    }
    if (_guardedSaveInFlight.has(btn)) return;
    _guardedSaveInFlight.add(btn);
    const prevLabel = btn.textContent;
    const savingLabel = (opts && opts.savingLabel) || 'Saving…';
    btn.disabled = true;
    btn.textContent = savingLabel;
    try {
        return await worker(btn);
    } finally {
        _guardedSaveInFlight.delete(btn);
        btn.disabled = false;
        btn.textContent = prevLabel;
    }
}

// The page-facing API. Pages reach these as window.krevonCommon.<name>;
// several are also plain globals (escapeHtml, showBanner, …) because
// older pages call them unqualified.
window.krevonCommon = {
    // Page frame and sidebar
    initTheme,
    createMainMenu,
    createPageLayout,
    pageSide,
    settleSide,
    userManages,
    toggleAccountMenu,
    choosePhoto,
    removePhoto,
    highlightActiveNav,
    toggleSidebar,
    toggleMobileNav,
    closeMobileNav,
    // Shared dialogs: Sync from Server (players) and the station backup
    // clean-up (server)
    openSyncModal,
    closeSyncModal,
    openCleanBackupsModal,
    closeCleanBackupsModal,
    // Progress panel, busy buttons, save guard, banners
    createLogDisplay,
    setLogContent,
    withButtonBusy,
    guardedSave,
    showBanner,
    hideBanner,
    // Station and schedule data
    fetchStationSummary,
    fetchScheduleSummary,
    fetchSchedule,
    renderSummaryTable,
    // Signed-in user
    fetchCurrentUser,
    applyUserToNav,
    logout,
    userHasCapability,
};

// ---------------------------------------------------------------------------
// Auth helpers
// ---------------------------------------------------------------------------

let _krevonUserCache = null;
let _krevonUserPromise = null;

async function fetchCurrentUser() {
    if (_krevonUserCache) return _krevonUserCache;
    if (_krevonUserPromise) return _krevonUserPromise;
    _krevonUserPromise = (async () => {
        try {
            const r = await fetch('/auth/me', { cache: 'no-store' });
            if (!r.ok) return null;
            const j = await r.json();
            _krevonUserCache = j.user || null;
            if (_krevonUserCache && j.colour) _krevonUserCache.colour = j.colour;
            if (_krevonUserCache) _krevonUserCache.photo = j.photo || '';
            window.krevonUser = _krevonUserCache;
            window.krevonPublic = !!j.public;
            return _krevonUserCache;
        } catch (_) { return null; }
        finally { _krevonUserPromise = null; }
    })();
    return _krevonUserPromise;
}

function userHasCapability(cap) {
    const u = _krevonUserCache || window.krevonUser;
    if (!u) return false;
    if (u.role === 'admin') return true;
    return Array.isArray(u.capabilities) && u.capabilities.includes(cap);
}

async function logout() {
    try { await fetch('/auth/logout', { method: 'POST' }); } catch (_) {}
    location.href = '/static/login.html';
}

function applyUserToNav(user) {
    // On a player portal there's no login at all — anonymous users
    // are expected (any household member sitting at a TV). Treat
    // "no user" on a player box as full-nav visibility so Watch TV,
    // Remote, Movies, Guide etc all show without prompting. Master
    // still gates everything via require_capability on its own
    // routes if the user clicks into anything that mutates.
    const role = (window.krevonRole
                  || sessionStorage.getItem('krevon-server-role')
                  || '').toLowerCase();
    const playerAnon = (!user && role === 'player');

    // Show/hide admin-only links + the sign-out row in the sidebar.
    // Admin-only links stay hidden on master without an admin login.
    // On a PLAYER box, admin-only links don't apply at all — players
    // are LAN-trusted (no per-box login required) so any UI nav that
    // happens to carry the krevon-admin-only class shows for the
    // anonymous local visitor. Channel Visibility used to wear that
    // class but no longer does (2026-05-03 — clients trusted).
    //
    // EXCEPTION: items also marked `krevon-master-only` are master-side
    // by definition (Stations / Schedule / Genres / Library Admin /
    // Live TV Settings / Clients / API Keys / Features / Backups) and
    // must STAY hidden on player boxes regardless of LAN trust. Without
    // this guard the playerAnon path below was un-hiding them after
    // applyHeadlessNavTweaks had hidden them — the user landed on
    // /static/player_channels.html (Channel Visibility) on a player
    // and saw master-only sidebar links that point to admin pages.
    const isMasterOnlyOnPlayer = (el) =>
        (role === 'player' && el.classList && el.classList.contains('krevon-master-only'));
    document.querySelectorAll('.krevon-admin-only').forEach(el => {
        if (isMasterOnlyOnPlayer(el)) { el.style.display = 'none'; return; }
        if (playerAnon) { el.style.display = ''; return; }
        el.style.display = (user && user.role === 'admin') ? '' : 'none';
    });
    // Capability-gated nav links (data-cap attribute). Covers both
    // sidebar rows AND p-subnav tab strips — the 2026-06-11 sidebar
    // consolidation moved per-page rows (each with its own cap) into
    // shared tab strips, so the tabs must carry the caps now (e.g.
    // the Adult tab in the Curation cluster must not even be visible
    // without library.adult.manage).
    document.querySelectorAll('.nav-link[data-cap], .p-subnav-link[data-cap]').forEach(el => {
        const cap = el.getAttribute('data-cap');
        if (isMasterOnlyOnPlayer(el)) { el.style.display = 'none'; return; }
        if (playerAnon) { el.style.display = ''; return; }
        if (!user) { el.style.display = 'none'; return; }
        if (user.role === 'admin' || (user.capabilities || []).includes(cap)) {
            el.style.display = '';
        } else {
            el.style.display = 'none';
        }
    });
    // A watcher only watches: on Watch's pages the tools for looking
    // after things (edit buttons, price and credit settings, Manage tabs)
    // are not shown to one. The server refuses them whatever a page
    // shows (krevon/sides.py); this keeps the page honest about it.
    document.body.classList.toggle('krevon-tier-watcher', !!user && user.role === 'watcher');
    // Remembered for the next page, which chooses its side before it
    // knows who is signed in; and this page's side put right if it was
    // chosen before that was known.
    try { sessionStorage.setItem('krevon-manages', userManages(user) ? '1' : '0'); } catch (_) {}
    const shellNow = document.querySelector('.app-shell');
    if (shellNow && shellNow.getAttribute('data-side') !== 'box') {
        const want = pageSide();
        if (shellNow.getAttribute('data-side') !== want) shellNow.setAttribute('data-side', want);
        document.body.setAttribute('data-krevon-side', want);
    }
    try { _oneMoviesPageOnWatch(); } catch (_) { /* the switches aren't known yet */ }
    // Who is signed in, at the foot of the menu: initial, name, tier.
    // Its menu holds the way between Watch and Admin (for whoever looks
    // after some part of the server) and signing out.
    const account = document.getElementById('krevon-account');
    if (account) {
        const sidebar = account.closest('.p-sidebar');
        if (sidebar) sidebar.classList.toggle('has-account', !!user);
        if (user) {
            account.style.display = '';
            const name = user.username || '';
            document.getElementById('krevon-account-name').textContent = name;
            _drawAccountLine(user);
            const dot = document.getElementById('krevon-account-dot');
            _drawAccountDot(dot, user);
            document.getElementById('krevon-account-btn').title = `Signed in as ${name}`;
            const sw = document.getElementById('krevon-account-switch');
            const side = pageSide();
            if (side === 'admin' && window.krevonPublic) {
                // The public address is Admin's door only: no way to Watch from it.
                sw.style.display = 'none';
            } else if (side === 'admin') {
                sw.href = '/';
                document.getElementById('krevon-account-switch-label').textContent = 'Watch';
                sw.style.display = '';
            } else if (side === 'watch' && userManages(user)) {
                sw.href = '/admin';
                document.getElementById('krevon-account-switch-label').textContent = 'Admin';
                sw.style.display = '';
            } else {
                sw.style.display = 'none';
            }
        } else {
            account.style.display = 'none';
        }
    }
}

// The line under the name: the person's tier and which server this is
// ("Admin · Living Room"). The server's name used to have a block of its
// own under the account; they are one block now.
function _drawAccountLine(user) {
    const line = document.getElementById('krevon-account-tier');
    if (!line) return;
    user = user || _krevonUserCache || window.krevonUser;
    const tier = user ? (({admin: 'Admin', manager: 'Manager', watcher: 'Watcher'})[user.role] || '') : '';
    const server = window.krevonServerName || '';
    line.textContent = [tier, server].filter(Boolean).join(' · ');
}

// The circle beside the name: the person's photo, or their initial in
// their own colour until they have given one.
function _drawAccountDot(dot, user) {
    if (!dot || !user) return;
    const name = user.username || '';
    dot.textContent = '';
    if (user.photo) {
        const img = document.createElement('img');
        img.src = user.photo;
        img.alt = '';
        // A photo that fails to load falls back to the initial.
        img.onerror = () => { user.photo = ''; _drawAccountDot(dot, user); };
        dot.appendChild(img);
        dot.style.background = 'transparent';
    } else {
        dot.textContent = (name.trim()[0] || '?').toUpperCase();
        dot.style.background = user.colour || '';
    }
    const label = document.getElementById('krevon-account-photo-label');
    if (label) label.textContent = user.photo ? 'Change photo' : 'Add a photo';
    const remove = document.getElementById('krevon-account-photo-remove');
    if (remove) remove.style.display = user.photo ? '' : 'none';
}

// A person's own photo (auth/me/photo): chosen from their files; the
// server keeps a small square copy and nothing else of the picture.
function choosePhoto(event) {
    if (event) { event.preventDefault(); event.stopPropagation(); }
    const input = document.getElementById('krevon-account-photo-file');
    if (!input) return;
    input.onchange = async () => {
        const file = input.files && input.files[0];
        input.value = '';
        if (!file) return;
        const body = new FormData();
        body.append('file', file);
        try {
            const r = await fetch('/auth/me/photo', { method: 'POST', body });
            const j = await r.json().catch(() => ({}));
            if (!r.ok) throw new Error(j.detail || `the server said ${r.status}`);
            const user = _krevonUserCache || window.krevonUser;
            if (user) { user.photo = j.photo || ''; _drawAccountDot(document.getElementById('krevon-account-dot'), user); }
            if (window.krevonToast) window.krevonToast('Photo saved.');
        } catch (e) {
            if (window.krevonToast) window.krevonToast(`Photo not saved: ${e.message || e}`, 'error');
            else alert(`Photo not saved: ${e.message || e}`);
        }
    };
    input.click();
}

async function removePhoto(event) {
    if (event) { event.preventDefault(); event.stopPropagation(); }
    if (!confirm('Remove your photo? Your initial shows in its place.')) return;
    try {
        const r = await fetch('/auth/me/photo', { method: 'DELETE' });
        if (!r.ok) throw new Error(`the server said ${r.status}`);
        const user = _krevonUserCache || window.krevonUser;
        if (user) { user.photo = ''; _drawAccountDot(document.getElementById('krevon-account-dot'), user); }
    } catch (e) {
        if (window.krevonToast) window.krevonToast(`Not removed: ${e.message || e}`, 'error');
    }
}

// The account menu: opened by the account button, closed by pressing
// anywhere else or Escape.
function toggleAccountMenu(event) {
    if (event) { event.preventDefault(); event.stopPropagation(); }
    const menu = document.getElementById('krevon-account-menu');
    const btn = document.getElementById('krevon-account-btn');
    if (!menu || !btn) return;
    const open = menu.hidden;
    menu.hidden = !open;
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open && !toggleAccountMenu._wired) {
        toggleAccountMenu._wired = true;
        const close = () => {
            const m = document.getElementById('krevon-account-menu');
            const b = document.getElementById('krevon-account-btn');
            if (m) m.hidden = true;
            if (b) b.setAttribute('aria-expanded', 'false');
        };
        document.addEventListener('click', e => {
            const a = document.getElementById('krevon-account');
            if (a && !a.contains(e.target)) close();
        });
        document.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
    }
}

// ---------------------------------------------------------------------
// Keeping the browser's password manager out of boxes that aren't a
// sign-in (2026-12-13).
//
// A browser that has the portal's sign-in saved looks for somewhere to
// put it on every page. It took search boxes for the username (the
// Features page's "Find a setting", the weather search) and boxes for a
// key or a PIN for the password: it once filled the portal's password
// into the Tailscale token boxes. `autocomplete="off"` does not stop it;
// browsers ignore that for what they take to be a sign-in.
//
// One guard for every page that loads this file (the sign-in and set-up
// pages do not, and are the only real sign-ins). It covers every search
// box, every box marked data-no-autofill, and every password-type box:
//   * the box is read-only until the person goes to it (a browser does
//     not fill a read-only box when a page opens); the first press,
//     touch or focus makes it an ordinary box again;
//   * it says it is not a sign-in in the ways browsers and the common
//     password managers read;
//   * and if something fills it anyway while the person is somewhere
//     else, it is emptied again.
// What a person types, pastes or has their password manager fill while
// they are IN the box is theirs and is left alone.
// ---------------------------------------------------------------------
function _autofillGuarded(el) {
    if (!el || el.tagName !== 'INPUT') return false;
    if (el.hasAttribute('data-sign-in')) return false;
    const type = (el.getAttribute('type') || 'text').toLowerCase();
    if (type === 'password' || type === 'search') return true;
    if (el.hasAttribute('data-no-autofill')) return true;
    if (type !== 'text') return false;
    return /^(search|find|filter)/i.test(el.getAttribute('placeholder') || '');
}

function _guardAgainstAutofill(el) {
    if (!_autofillGuarded(el) || el.dataset.krevonGuarded) return;
    el.dataset.krevonGuarded = '1';
    const type = (el.getAttribute('type') || 'text').toLowerCase();
    // A key or a PIN is "a new password" to a browser: one it must not
    // fill from what it has saved. A search box is nothing it knows.
    const want = type === 'password' ? 'new-password' : 'off';
    const has = (el.getAttribute('autocomplete') || '').toLowerCase();
    if (!has || has === 'off' || has === 'on') el.setAttribute('autocomplete', want);
    el.setAttribute('data-1p-ignore', '');
    el.setAttribute('data-lpignore', 'true');
    el.setAttribute('data-bwignore', '');
    el.setAttribute('data-form-type', 'other');
    if (document.activeElement !== el && !el.readOnly && !el.disabled) {
        el.readOnly = true;
        el.dataset.krevonHeld = '1';
    }
}

function _releaseFromAutofillGuard(el) {
    if (el && el.dataset && el.dataset.krevonHeld) {
        delete el.dataset.krevonHeld;
        el.readOnly = false;
    }
}

function _emptyIfAutofilled(el) {
    if (!_autofillGuarded(el) || document.activeElement === el) return;
    let filled = false;
    try { filled = el.matches(':autofill'); } catch (_) {
        try { filled = el.matches(':-webkit-autofill'); } catch (_) { /* neither known */ }
    }
    if (!filled) return;
    el.value = '';
    el.dispatchEvent(new Event('input', { bubbles: true }));
}

(function _installAutofillGuard() {
    const sweep = (root) => {
        if (!root || !root.querySelectorAll) return;
        if (root.tagName === 'INPUT') _guardAgainstAutofill(root);
        root.querySelectorAll('input').forEach(el => {
            _guardAgainstAutofill(el);
            _emptyIfAutofilled(el);
        });
    };
    // Pages build themselves after they load: guard boxes as they appear.
    try {
        new MutationObserver(changes => {
            for (const c of changes) c.addedNodes.forEach(n => { if (n.nodeType === 1) sweep(n); });
        }).observe(document.documentElement, { childList: true, subtree: true });
    } catch (_) { /* no observer: the sweeps below still run */ }
    document.addEventListener('DOMContentLoaded', () => sweep(document));
    // Going to a box makes it an ordinary box, before the press lands.
    ['pointerdown', 'touchstart', 'focusin'].forEach(kind =>
        document.addEventListener(kind, e => _releaseFromAutofillGuard(e.target), true));
    // Filled from outside while the person is elsewhere: emptied again.
    ['input', 'change'].forEach(kind =>
        document.addEventListener(kind, e => _emptyIfAutofilled(e.target), true));
    // Some browsers only show what they filled after the first press or
    // key anywhere on the page, and say nothing when they do: look then,
    // and a few times while the page settles.
    let looks = 0;
    const look = () => { sweep(document); if (++looks < 6) setTimeout(look, 700); };
    window.addEventListener('load', look);
    ['pointerdown', 'keydown'].forEach(kind =>
        document.addEventListener(kind, () => setTimeout(() => sweep(document), 0), { capture: true, once: true }));
})();

// Music started in Watch's Music goes on while the other Watch pages are
// looked at (2026-12-17). The player (static/music_player.js: the bar,
// Now playing, the queue kept for the tab) was loaded by music.html alone,
// so the music stopped on the way to Movies, TV Shows or Games and was
// only picked up on the way back. A Watch page with music kept for this
// tab now loads the player too; it picks the song up where the last page
// left it. A page with no music kept loads nothing.
(function carryMusic() {
    function go() {
        try {
            if (window.krevonMusic || !sessionStorage.getItem('krevon-music')) return;
            if (document.querySelector('script[src*="/static/music_player.js"]')) return;
            if (pageSide() !== 'watch') return;
        } catch (_) { return; }
        const s = document.createElement('script');
        s.src = '/static/music_player.js?v=' + PORTAL_ASSET_VERSION;
        document.head.appendChild(s);
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', go); else go();
})();

// Auto-bootstrap: every portal page that includes common.js gets a
// best-effort login probe + nav refresh once the DOM is up. Errors
// (no auth, no endpoint, etc.) are swallowed — pre-Phase-1 pages
// keep working as-is.
// Who is signed in is asked for now, while the rest of the page's files
// come down, not once they all have (2026-12-17): every page waits on it.
try { fetchCurrentUser(); } catch (_) { /* ignore */ }
document.addEventListener('DOMContentLoaded', async () => {
    try {
        const u = await fetchCurrentUser();
        applyUserToNav(u);
    } catch (_) { /* ignore */ }
});
