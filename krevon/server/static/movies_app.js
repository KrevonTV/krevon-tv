/*
  Movies on Watch, in a browser: the Movies the TVs have (2026-12-16).

  Until now a watcher's Movies was one of two pages: a grid with a Watch
  button where the household has PPV off, or the rental grid and its popup
  where it has PPV on. The TVs' channel 3 had grown past both (a movie
  across the top, Continue watching, My List, "Because you watched…",
  Recently added, a row for each genre, a movie's own page with More like
  this). This is that hub, laid out for a mouse, and it is the one page a
  watcher has for movies whichever way the household has PPV:

    PPV off   every movie plays: Play, or Resume and Start over, with the
              person's place kept as on the TVs.
    PPV on    a movie is rented with the week's credits, then watched
              (Watch, or Resume and Start over once partway through: its
              place is kept as any movie's, 2026-12-17); the credits are at
              the top, a rented movie says so, and a rental can be taken
              back while its refund window is open.

  A row is one line of as many posters as fit, with "See all" for the rest
  (#/see/<row>); a movie's page is #/movie/<key>, so the browser's Back
  works through them. The search box shows the matching movies and nothing
  else.

  Asked of the server, as the TVs ask:
    GET  /ppv/movies/all                 the movies (the ones offered)
    GET  /ppv/credits/status             PPV on or off (look), the credits
    GET  /ppv/credits/rented             this week's rentals, refund time left
    GET  /watch-progress/movies          the movies the person is partway through
    GET  /library/movies/my-list         the person's My List
    GET  /library/movies/for-you         today's pick and the person's rows
    PUT/DELETE /library/movies/<uuid>/my-list
    POST /watch-progress/continue/remove
    POST /ppv/credits/try-purchase       rent
    POST /ppv/credits/finalize-watch     take a rental back (watched 0 s)
    POST /ppv/stream/start               a rented movie's stream
  Admin's Movies and PPV pages (prices, the PIN, bonus credits, the
  history, a movie's details) are as they were.
*/
(function () {
    'use strict';

    const RECENT_DAYS = 30;       // Recently added: came into the library within this
    const RECENT_MAX = 12;
    const GENRE_MIN = 3;          // a genre with fewer movies has no row
    const LIKE_MAX = 18;

    let root = null;
    let MOVIES = [];              // the movies offered, A–Z
    let BY_KEY = {};
    let FAILED = false;
    let RENT = true;              // PPV on: rent, then watch. Off: every movie plays.
    let CAN_RENT = true;          // this person's account may rent (Rent PPV; an admin always)
    let CREDITS = null;           // the week's credits (PPV on)
    let RENTED = {};              // filename → when its refund window closes (ms; 0 closed)
    let SPOTS = {};               // uuid → {pos, dur}: the person's place (PPV off)
    let CONTINUING = [];          // movies partway through, the latest first
    let MYLIST = [];              // entry uuids, the newest first
    let FOR_YOU = null;
    let ROWS = [];                // the rows above All movies: {key, title, kind, items}
    let HERO = null;              // the movie across the top: {movie, kick}
    let search = '';
    let sort = 'alpha';
    let loaded = false;
    let said = null;              // what a movie's page says under its buttons: {key, text, bad}
    let refundTick = null;
    let toastTimer = null;

    function esc(s) {
        if (s == null) return '';
        return String(s).replace(/[&<>"']/g,
            c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    }
    function plural(n, one, many) { return `${n} ${n === 1 ? one : many}`; }
    function clock(seconds) {
        const s = Math.max(0, Math.floor(seconds || 0));
        const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
        return h ? `${h}:${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}` : `${m}:${String(r).padStart(2, '0')}`;
    }
    function runs(seconds) {
        const t = Math.round(Number(seconds) || 0);
        if (t <= 0) return '';
        const h = Math.floor(t / 3600), m = Math.round((t % 3600) / 60);
        return h ? `${h}h ${m}m` : `${m}m`;
    }
    async function getJSON(url) {
        try {
            const r = await fetch(url, { credentials: 'same-origin' });
            return r.ok ? await r.json() : null;
        } catch (_) { return null; }
    }
    // {ok, status, data}: a request that changes something, with the
    // server's reason when it says no.
    async function send(method, url, body) {
        try {
            const r = await fetch(url, {
                method, credentials: 'same-origin',
                headers: body ? { 'Content-Type': 'application/json' } : {},
                body: body ? JSON.stringify(body) : undefined });
            let data = null;
            try { data = await r.json(); } catch (_) { /* no body */ }
            return { ok: r.ok, status: r.status, data };
        } catch (_) { return { ok: false, status: 0, data: null }; }
    }
    function toast(text) {
        let box = document.getElementById('mvx-toast');
        if (!box) {
            box = document.createElement('div');
            box.id = 'mvx-toast';
            box.className = 'mvx-toast';
            box.setAttribute('role', 'status');
            document.body.appendChild(box);
        }
        box.textContent = text;
        box.hidden = false;
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => { box.hidden = true; }, 3200);
    }

    // ---- the movies -----------------------------------------------------
    function shape(c) {
        const nfo = c.nfo || {};
        const poster = c.has_image === false ? '' : (c.image_url || '');
        return {
            key: c.entry_uuid || ('f:' + c.filename),
            uuid: c.entry_uuid || '',
            filename: c.filename || '',
            channel: c.channel_number || null,
            title: nfo.title || c.filename || '',
            year: parseInt(String(nfo.info || '').slice(0, 4), 10) || 0,
            plot: nfo.description || '',
            poster,
            backdrop: c.backdrop_url || '',
            genres: (c.genres || []).filter(Boolean),
            added: c.added_at || '',
            duration: Number(c.duration) || 0,
            cost: Math.max(1, parseInt(c.credits_cost, 10) || 1),
        };
    }
    // A wide picture of its own (some movies have only their poster).
    function wide(m) { return !!m.backdrop && m.backdrop !== m.poster; }
    function rented(m) { return Object.prototype.hasOwnProperty.call(RENTED, m.filename); }
    function onList(m) { return !!m.uuid && MYLIST.includes(m.uuid); }
    function spotOf(m) {
        const s = m.uuid && SPOTS[m.uuid];
        return s && s.pos > 10 ? s : null;
    }
    // The place to show and resume from: any movie's with PPV off; with
    // PPV on, a rented movie's (one not rented can't be played).
    function placeOf(m) { return (!RENT || rented(m)) ? spotOf(m) : null; }
    function line(m) {
        return [m.year || '', runs(m.duration), m.genres.slice(0, 3).join(' · ')].filter(Boolean).join(' · ');
    }
    function costWords(m) { return plural(m.cost, 'credit', 'credits'); }
    function movieHref(m) { return '#/movie/' + encodeURIComponent(m.key); }

    // More like it: the movies sharing the most of its genres, the ones
    // nearest its year first; two genres in common when it has two, unless
    // that leaves fewer than six (the TVs' rule).
    function like(m) {
        const mine = new Set(m.genres);
        const scored = [];
        MOVIES.forEach(o => {
            if (o === m) return;
            const n = o.genres.filter(g => mine.has(g)).length;
            if (n > 0) scored.push({ o, n, d: (m.year > 0 && o.year > 0) ? Math.abs(m.year - o.year) : 99 });
        });
        let close = scored.filter(x => x.n >= (mine.size >= 2 ? 2 : 1));
        if (close.length < 6) close = scored;
        close.sort((a, b) => (b.n - a.n) || (a.d - b.d) || a.o.title.localeCompare(b.o.title, undefined, { sensitivity: 'base' }));
        const out = close.slice(0, LIKE_MAX).map(x => x.o);
        return out.length >= 3 ? out : [];
    }

    // ---- cards ----------------------------------------------------------
    function picture(url) {
        return url ? `<img src="${esc(url)}" alt="" loading="lazy" onerror="this.remove()">` : '';
    }
    function posterCard(m) {
        const s = placeOf(m);
        const edge = s && s.dur > 0 ? `<div class="prog" style="width:${Math.min(100, (s.pos / s.dur) * 100).toFixed(1)}%"></div>` : '';
        const tag = RENT && rented(m) ? '<span class="mvx-tag">Rented</span>' : '';
        return `
            <a class="mvx-poster" href="${movieHref(m)}" title="${esc(m.title)}">
                <div class="mvx-art"><span class="word">${esc(m.title)}</span>${picture(m.poster)}${tag}${edge}</div>
                <div class="mvx-cap"><div class="mvx-title">${esc(m.title)}</div><div class="mvx-sub">${esc(m.year || '')}</div></div>
            </a>`;
    }
    // A movie in progress: its wide picture, how far along, how long is left.
    function stillCard(m) {
        const s = spotOf(m) || { pos: 0, dur: 0 };
        const dur = s.dur || m.duration || 0;
        const pct = dur > 0 ? Math.min(100, (s.pos / dur) * 100) : 0;
        const left = dur > 0 ? Math.max(0, Math.round((dur - s.pos) / 60)) : 0;
        return `
            <a class="mvx-ep" href="${movieHref(m)}" data-uuid="${esc(m.uuid)}" title="${esc(m.title)}">
                <button type="button" class="mvx-ep-remove" title="Take off Continue watching" aria-label="Take ${esc(m.title)} off Continue watching">×</button>
                <div class="mvx-still"><span class="word">${esc(m.title)}</span>${picture(m.backdrop || m.poster)}
                    ${pct > 0 ? `<div class="prog" style="width:${pct.toFixed(1)}%"></div>` : ''}
                </div>
                <div class="mvx-ep-body">
                    <div class="mvx-ep-name">${esc(m.title)}</div>
                    <div class="mvx-ep-left">${left > 0 ? left + ' min left' : 'in progress'}</div>
                </div>
            </a>`;
    }
    function cardsOf(row) {
        return row.kind === 'continue' ? row.items.map(stillCard) : row.items.map(posterCard);
    }

    // ---- a movie's buttons ----------------------------------------------
    // PPV off: Play, or Resume and Start over. PPV on: Rent for its
    // credits, or Watch (and Refund while the window is open) once rented.
    function mainButtons(m, where) {
        if (RENT) {
            if (!rented(m)) {
                if (!CAN_RENT) return '';
                return `<button type="button" class="mvx-btn play" data-rent="${esc(m.key)}" data-where="${where}">Rent · ${esc(costWords(m))}</button>`;
            }
            // Partway through it: Resume, and Start over on its page.
            const at = spotOf(m);
            let out = at
                ? `<button type="button" class="mvx-btn play" data-watch="${esc(m.key)}" data-at="${at.pos}">▶ Resume ${clock(at.pos)}</button>`
                : `<button type="button" class="mvx-btn play" data-watch="${esc(m.key)}" data-at="0">▶ Watch</button>`;
            if (at && where === 'page') out += `<button type="button" class="mvx-btn" data-watch="${esc(m.key)}" data-at="0">Start over</button>`;
            if (where === 'page' && RENTED[m.filename] > Date.now()) {
                out += `<button type="button" class="mvx-btn" data-refund="${esc(m.key)}">Refund (${clock((RENTED[m.filename] - Date.now()) / 1000)})</button>`;
            }
            return out;
        }
        if (!m.uuid) return '';
        const s = spotOf(m);
        if (!s) return `<button type="button" class="mvx-btn play" data-play="${esc(m.key)}" data-at="0">▶ Play</button>`;
        let out = `<button type="button" class="mvx-btn play" data-play="${esc(m.key)}" data-at="${s.pos}">▶ Resume ${clock(s.pos)}</button>`;
        if (where === 'page') out += `<button type="button" class="mvx-btn" data-play="${esc(m.key)}" data-at="0">Start over</button>`;
        return out;
    }
    function listButton(m) {
        if (!m.uuid) return '';
        return `<button type="button" class="mvx-btn" data-list="${esc(m.key)}" aria-pressed="${onList(m)}">${onList(m) ? '✓' : '＋'} My List</button>`;
    }

    // ---- the movie across the top ---------------------------------------
    function heroHtml() {
        if (!HERO) return '';
        const m = HERO.movie;
        const s = placeOf(m);
        const pct = s && s.dur > 0 ? Math.min(100, (s.pos / s.dur) * 100) : 0;
        return `
            <section class="mvx-hero">
                <div class="bd"><img src="${esc(m.backdrop)}" alt="" onerror="this.remove()"></div><div class="scrim"></div>
                <div class="in">
                    <div class="kick">${esc(HERO.kick)}</div>
                    <div class="title">${esc(m.title)}</div>
                    <div class="meta">${esc(line(m))}</div>
                    <div class="mvx-btns">${mainButtons(m, 'top')}<a class="mvx-btn" href="${movieHref(m)}">More info</a></div>
                </div>
                ${pct > 0 ? `<div class="prog" style="width:${pct.toFixed(1)}%"></div>` : ''}
            </section>`;
    }

    // ---- a movie's page --------------------------------------------------
    function pageHtml(m) {
        const more = like(m);
        const s = placeOf(m);
        const remove = s ? `<button type="button" class="mvx-btn" data-remove="${esc(m.key)}">Remove</button>` : '';
        const note = said && said.key === m.key ? said : null;
        let standing = '';
        if (RENT) {
            standing = rented(m) ? 'Rented this week: it plays as often as you like until the week ends.'
                : !CAN_RENT ? 'Your account can’t rent movies. One the household has rented this week plays here.'
                : (CREDITS ? `${plural(CREDITS.remaining, 'credit', 'credits')} left this week.` : '');
        }
        const art = wide(m) ? `<div class="bd"><img src="${esc(m.backdrop)}" alt="" onerror="this.remove()"></div>`
            : (m.poster ? `<div class="bd soft"><img src="${esc(m.poster)}" alt="" onerror="this.remove()"></div>` : '');
        return `
            <section class="mvx-hero page" data-page="${esc(m.key)}">
                ${art}<div class="scrim"></div>
                <div class="in">
                    <div class="title">${esc(m.title)}</div>
                    <div class="meta">${esc(line(m))}</div>
                    ${m.plot ? `<p class="mvx-plot">${esc(m.plot)}</p>` : ''}
                    <div class="mvx-btns">${mainButtons(m, 'page')}${listButton(m)}${remove}</div>
                    <div class="mvx-said${note && note.bad ? ' bad' : ''}" role="status">${esc(note ? note.text : standing)}</div>
                </div>
            </section>
            ${more.length ? `<h2 class="mvx-like-h">More like this</h2><div class="mvx-grid">${more.map(posterCard).join('')}</div>` : ''}`;
    }
    // The Refund button counts its window down while a movie's page is up.
    function watchRefund() {
        clearInterval(refundTick);
        refundTick = null;
        const btn = root && root.querySelector('[data-refund]');
        if (!btn) return;
        const m = BY_KEY[btn.getAttribute('data-refund')];
        refundTick = setInterval(() => {
            const left = m ? (RENTED[m.filename] - Date.now()) / 1000 : 0;
            if (!btn.isConnected) { clearInterval(refundTick); refundTick = null; return; }
            if (left <= 0) { clearInterval(refundTick); refundTick = null; btn.remove(); return; }
            btn.textContent = `Refund (${clock(left)})`;
        }, 1000);
    }

    // ---- the page --------------------------------------------------------
    function rowHtml(row) {
        return `
            <section class="mvx-row" data-row="${esc(row.key)}">
                <div class="mvx-row-h"><h2>${esc(row.title)}</h2>
                    <a href="#/see/${encodeURIComponent(row.key)}" data-if-cut hidden>See all</a></div>
                <div class="mvx-track${row.kind === 'continue' ? ' wide' : ''}">${cardsOf(row).join('')}</div>
            </section>`;
    }
    // A row is one line: the cards past it are out of sight (and out of
    // the Tab key's way), and "See all" shows while some are.
    function trimRows() {
        if (!root) return;
        root.querySelectorAll('.mvx-row').forEach(box => {
            const cards = Array.from(box.querySelectorAll('.mvx-track > *'));
            if (!cards.length) return;
            cards.forEach(c => { c.style.visibility = ''; });
            const top = cards[0].offsetTop;
            let cut = 0;
            cards.forEach(c => { if (c.offsetTop > top + 2) { c.style.visibility = 'hidden'; cut += 1; } });
            const link = box.querySelector('.mvx-row-h a[data-if-cut]');
            if (link) link.hidden = !cut;
        });
    }
    function sorted() {
        if (sort !== 'added') return MOVIES;
        return MOVIES.slice().sort((a, b) => String(b.added).localeCompare(String(a.added)));
    }
    function route() {
        const h = location.hash || '';
        let m = h.match(/^#\/movie\/(.+)$/);
        if (m) return { movie: decodeURIComponent(m[1]) };
        m = h.match(/^#\/see\/(.+)$/);
        if (m) return { see: decodeURIComponent(m[1]) };
        return {};
    }
    function creditsHtml() {
        const pill = document.getElementById('mvx-credits');
        if (!pill) return;
        pill.hidden = !(RENT && CREDITS);
        if (pill.hidden) return;
        const ends = CREDITS.week_ends_at ? new Date(CREDITS.week_ends_at) : null;
        const when = ends && !isNaN(ends) ? ends.toLocaleString([], { weekday: 'long', hour: 'numeric' }) : '';
        pill.innerHTML = `<b>${esc(CREDITS.remaining)}</b> of ${esc(CREDITS.total_allowance)} ${CREDITS.total_allowance === 1 ? 'credit' : 'credits'} left this week`;
        pill.title = when ? `New credits ${when}` : '';
    }
    function render() {
        const view = document.getElementById('mvx-view');
        if (!view || !loaded) return;
        clearInterval(refundTick);
        refundTick = null;
        creditsHtml();
        const at = route();
        const back = document.getElementById('mvx-back');
        back.hidden = !((at.movie || at.see) && !search);
        if (search) {
            const hits = MOVIES.filter(m => m.title.toLowerCase().includes(search));
            view.innerHTML = `<h1>${hits.length ? plural(hits.length, 'movie', 'movies') : 'No movies'} matching “${esc(search)}”</h1>` +
                (hits.length ? `<div class="mvx-grid">${hits.map(posterCard).join('')}</div>` : '');
            return;
        }
        if (at.movie) {
            const m = BY_KEY[at.movie];
            if (m) {
                view.innerHTML = pageHtml(m);
                watchRefund();
                return;
            }
            back.hidden = true;
        }
        if (at.see) {
            const row = ROWS.find(r => r.key === at.see);
            if (row) {
                view.innerHTML = `<h1>${esc(row.title)}</h1>` +
                    `<div class="mvx-grid${row.kind === 'continue' ? ' wide' : ''}">${cardsOf(row).join('')}</div>`;
                return;
            }
            back.hidden = true;
        }
        if (!MOVIES.length) {
            view.innerHTML = `<div class="mvx-note">${FAILED ? 'The library didn’t answer. Open Movies again in a moment.'
                                                             : 'No movies in the library yet.'}</div>`;
            return;
        }
        view.innerHTML = heroHtml() + ROWS.map(rowHtml).join('') + `
            <div class="mvx-all-h">
                <h2>All movies</h2><span class="n">${plural(MOVIES.length, 'movie', 'movies')}</span>
                <span class="sort">
                    <button type="button" class="mvx-btn${sort === 'alpha' ? ' on' : ''}" data-sort="alpha">A–Z</button>
                    <button type="button" class="mvx-btn${sort === 'added' ? ' on' : ''}" data-sort="added">Newest first</button>
                </span>
            </div>
            <div class="mvx-grid">${sorted().map(posterCard).join('')}</div>`;
        trimRows();
    }
    // A movie's page, a row's page and the hub start at the top; a change
    // on the page (a button) leaves the page where it is.
    function onRoute() {
        said = null;
        render();
        window.scrollTo(0, 0);
        const at = route();
        if (at.movie) lookUpSpot(BY_KEY[at.movie]);
    }

    // ---- the rows and the movie across the top ---------------------------
    function recentMovies() {
        const cutoff = Date.now() - RECENT_DAYS * 86400000;
        return MOVIES.filter(m => {
            // "YYYY-MM-DD HH:MM:SS", UTC.
            const t = Date.parse(String(m.added).slice(0, 19).replace(' ', 'T') + 'Z');
            return !isNaN(t) && t >= cutoff;
        }).sort((a, b) => String(b.added).localeCompare(String(a.added))).slice(0, RECENT_MAX);
    }
    function build() {
        const byUuid = {};
        MOVIES.forEach(m => { if (m.uuid) byUuid[m.uuid] = m; });
        const continuing = RENT ? [] : CONTINUING.map(u => byUuid[u]).filter(Boolean);
        const recent = recentMovies();
        const rows = [];
        if (RENT) {
            // What was rented this week, first: it is what they came for.
            const mine = MOVIES.filter(rented);
            if (mine.length) rows.push({ key: 'rented', title: 'Rented this week', kind: 'movies', items: mine });
        }
        if (continuing.length) rows.push({ key: 'continue', title: 'Continue watching', kind: 'continue', items: continuing });
        const listed = MYLIST.map(u => byUuid[u]).filter(Boolean);
        if (listed.length) rows.push({ key: 'list', title: 'My List', kind: 'movies', items: listed });
        ((FOR_YOU && FOR_YOU.rows) || []).forEach((row, i) => {
            const items = (row.movies || []).map(u => byUuid[u]).filter(Boolean);
            if (items.length >= 3) rows.push({ key: 'for-' + i, title: row.title, kind: 'movies', items });
        });
        if (recent.length) rows.push({ key: 'recent', title: 'Recently added', kind: 'movies', items: recent });
        // A row for each genre, a movie in every one it carries; the
        // fullest first.
        const byGenre = {};
        MOVIES.forEach(m => m.genres.forEach(g => { (byGenre[g] = byGenre[g] || []).push(m); }));
        Object.keys(byGenre).filter(g => byGenre[g].length >= GENRE_MIN)
            .sort((a, b) => (byGenre[b].length - byGenre[a].length) || a.localeCompare(b))
            .forEach(g => rows.push({ key: 'genre-' + g, title: g, kind: 'movies', items: byGenre[g] }));
        ROWS = rows;

        // Across the top: the movie this person is partway through; else
        // the server's pick for them today; else the newest; else today's
        // for everyone. Only a movie with a wide picture of its own.
        const wides = MOVIES.filter(wide);
        const pick = FOR_YOU && FOR_YOU.hero && byUuid[FOR_YOU.hero.entry_uuid];
        if (continuing.length && wide(continuing[0])) HERO = { movie: continuing[0], kick: 'Continue watching' };
        else if (pick && wide(pick)) HERO = { movie: pick, kick: FOR_YOU.hero.reason || 'Picked for you today' };
        else if (recent.length && wide(recent[0])) HERO = { movie: recent[0], kick: 'Just added' };
        else if (wides.length) HERO = { movie: wides[Math.floor(Date.now() / 86400000) % wides.length], kick: 'Tonight’s movie' };
        else HERO = null;
    }

    function takeSpots(prog) {
        SPOTS = {};
        CONTINUING = [];
        ((prog && prog.items) || []).forEach(it => {
            if (!it.entry_uuid) return;
            SPOTS[it.entry_uuid] = { pos: Number(it.position_seconds) || 0, dur: Number(it.duration_seconds) || 0 };
            CONTINUING.push(it.entry_uuid);
        });
    }
    function takeRented(answer) {
        RENTED = {};
        ((answer && answer.filenames) || []).forEach(f => { RENTED[f] = 0; });
        ((answer && answer.purchases) || []).forEach(p => {
            if (!p || !p.filename) return;
            const left = Number(p.refund_seconds_left) || 0;
            RENTED[p.filename] = left > 0 ? Date.now() + left * 1000 : 0;
        });
    }
    // PPV on or off, as the TVs' channel 3 is told (look); with Movies
    // switched off for the TVs nobody rents here either, as before.
    function takeStatus(status, features) {
        CREDITS = status || null;
        const off = (status && status.look === 'movies') || (features && features.features && features.features.ppv === false);
        RENT = !off;
    }

    async function load() {
        const [all, status, features, prog, mine, forYou, rentals] = await Promise.all([
            getJSON('/ppv/movies/all'),
            getJSON('/ppv/credits/status'),
            getJSON('/system/features'),
            getJSON('/watch-progress/movies?limit=12'),
            getJSON('/library/movies/my-list'),
            getJSON('/library/movies/for-you'),
            getJSON('/ppv/credits/rented'),
        ]);
        FAILED = !all;
        MOVIES = ((all && all.movies) || []).map(shape)
            .sort((a, b) => a.title.localeCompare(b.title, undefined, { sensitivity: 'base' }));
        BY_KEY = {};
        MOVIES.forEach(m => { BY_KEY[m.key] = m; });
        takeStatus(status, features);
        // Renting is for an account that has it (Rent PPV); browsing, and
        // watching what the household rented, are for everyone.
        const who = window.krevonUser;
        CAN_RENT = !who || who.role === 'admin' || (who.capabilities || []).includes('premium.ppv.rent');
        takeSpots(prog);
        takeRented(rentals);
        MYLIST = (mine && mine.movies) || [];
        FOR_YOU = forYou;
        build();
        loaded = true;
        onRoute();
    }
    // After something changed what the rows hold: the person's places, the
    // rentals and the credits again, and the page as it is now.
    async function refresh() {
        const [status, prog, rentals] = await Promise.all([
            getJSON('/ppv/credits/status'), getJSON('/watch-progress/movies?limit=12'), getJSON('/ppv/credits/rented')]);
        if (status) CREDITS = status;
        if (prog) takeSpots(prog);
        if (rentals) takeRented(rentals);
        build();
        render();
    }
    // The saved place of a movie that is not among the latest twelve.
    async function lookUpSpot(m) {
        if ((RENT && !rented(m)) || !m || !m.uuid || SPOTS[m.uuid]) return;
        const d = await getJSON('/watch-progress/' + encodeURIComponent(m.uuid));
        if (!d || d.completed_at || d.completed) return;
        const pos = Number(d.position_seconds) || 0;
        if (pos <= 10) return;
        SPOTS[m.uuid] = { pos, dur: Number(d.duration_seconds) || 0 };
        if (route().movie === m.key) render();
    }

    // ---- what the buttons do ---------------------------------------------
    function say(m, text, bad) {
        said = { key: m.key, text, bad: !!bad };
        if (route().movie === m.key) render(); else toast(text);
    }
    function play(m, at) {
        if (!window.KrevonWebPlayer || !window.KrevonWebPlayer.open) { say(m, 'The player didn’t load. Open Movies again.', true); return; }
        window.KrevonWebPlayer.open({ entryUuid: m.uuid, startAt: Number(at) || 0, onClose: () => { refresh(); } });
    }
    async function rent(m, btn, where) {
        btn.disabled = true;
        btn.textContent = 'Renting…';
        const r = await send('POST', '/ppv/credits/try-purchase', { filename: m.filename });
        if (!r.ok) {
            btn.disabled = false;
            btn.textContent = `Rent · ${costWords(m)}`;
            const why = r.status === 402 ? 'No credits left this week for this movie.'
                : r.status === 403 ? 'Your account can’t rent movies.'
                : ((r.data && r.data.detail) || 'That couldn’t be rented just now.');
            say(m, why, true);
            return;
        }
        RENTED[m.filename] = Date.now() + ((CREDITS && CREDITS.grace_seconds) || 600) * 1000;
        said = { key: m.key, text: 'Rented. It can be taken back while Refund shows.', bad: false };
        await refresh();
        // Rented from the top of the hub: on to its page, where Watch and
        // Refund are.
        if (where !== 'page') location.hash = movieHref(m);
    }
    // A rented movie's stream, from `at` seconds in (0: its start). The
    // place is kept as any movie's is, so it resumes next time, here and
    // on the other screens.
    async function watch(m, btn, at) {
        if (!window.KrevonWebPlayer || !window.KrevonWebPlayer.open) { say(m, 'The player didn’t load. Open Movies again.', true); return; }
        const was = btn.textContent;
        btn.disabled = true;
        btn.textContent = 'Starting…';
        const r = await send('POST', '/ppv/stream/start', { filename: m.filename, channel_number: m.channel });
        btn.disabled = false;
        btn.textContent = was;
        const d = r.data || {};
        if (!r.ok || !d.token || !d.stream_url) {
            say(m, d.detail || 'The movie couldn’t be started just now.', true);
            return;
        }
        // The stream may be the server's own address (a TV box's page asks
        // the server): stopping it goes to the same place.
        let origin = location.origin;
        try { origin = new URL(d.stream_url, location.href).origin; } catch (_) { /* this server */ }
        window.KrevonWebPlayer.open({
            playlistUrl: d.stream_url,
            stopUrl: `${origin}/ppv/stream/${encodeURIComponent(d.token)}/stop`,
            title: m.title, showTitle: 'PPV',
            durationSeconds: m.duration || null,
            entryUuid: m.uuid || undefined, keepPlace: !!m.uuid, startAt: Number(at) || 0,
            onClose: () => { afterWatching(m); },
        });
    }
    // The player closed. The server takes a rental back by itself when the
    // movie is stopped early inside its refund window (the TVs' rule): the
    // rentals are read again once the stop has reached it, and the page
    // says so if that is what happened.
    async function afterWatching(m) {
        await new Promise(done => setTimeout(done, 1500));
        const was = rented(m);
        await refresh();
        if (was && !rented(m)) say(m, 'Stopped early, so the rental was taken back: the credit is yours again.');
    }
    async function refund(m, btn) {
        btn.disabled = true;
        btn.textContent = 'Refunding…';
        await send('POST', '/ppv/credits/finalize-watch', { filename: m.filename, watched_seconds: 0 });
        // What the server holds now is the answer (a rental stopped early
        // may have been taken back already).
        await refresh();
        said = rented(m) ? { key: m.key, text: 'The refund window has closed.', bad: true }
                         : { key: m.key, text: 'Refunded: the credit is back.', bad: false };
        render();
    }
    async function toggleList(m, btn) {
        const on = !onList(m);
        btn.disabled = true;
        const r = await send(on ? 'PUT' : 'DELETE', `/library/movies/${encodeURIComponent(m.uuid)}/my-list`);
        if (!r.ok || !r.data || !Array.isArray(r.data.movies)) {
            btn.disabled = false;
            toast('My List couldn’t be changed just now.');
            return;
        }
        MYLIST = r.data.movies;
        build();
        render();
        toast(on ? 'On My List' : 'Off My List');
    }
    // Off Continue watching: it plays from its start again (what was
    // watched of it stays in the person's history).
    async function removeSpot(m, btn) {
        if (btn) btn.disabled = true;
        const r = await send('POST', '/watch-progress/continue/remove', { entry_uuid: m.uuid });
        if (!r.ok) {
            if (btn) btn.disabled = false;
            toast('That couldn’t be removed just now.');
            return;
        }
        delete SPOTS[m.uuid];
        CONTINUING = CONTINUING.filter(u => u !== m.uuid);
        build();
        render();
        toast('Off Continue watching: it plays from the start');
    }

    function onClick(ev) {
        const t = ev.target;
        const x = t.closest('.mvx-ep-remove');
        if (x) {
            ev.preventDefault();
            const card = x.closest('.mvx-ep');
            const m = card && MOVIES.find(o => o.uuid && o.uuid === card.dataset.uuid);
            if (m) removeSpot(m, x);
            return;
        }
        const pick = (name) => {
            const b = t.closest(`[data-${name}]`);
            const m = b && BY_KEY[b.getAttribute(`data-${name}`)];
            return m ? { b, m } : null;
        };
        let hit;
        if ((hit = pick('play'))) { play(hit.m, hit.b.getAttribute('data-at')); return; }
        if ((hit = pick('rent'))) { rent(hit.m, hit.b, hit.b.getAttribute('data-where')); return; }
        if ((hit = pick('watch'))) { watch(hit.m, hit.b, hit.b.getAttribute('data-at')); return; }
        if ((hit = pick('refund'))) { refund(hit.m, hit.b); return; }
        if ((hit = pick('list'))) { toggleList(hit.m, hit.b); return; }
        if ((hit = pick('remove'))) { removeSpot(hit.m, hit.b); return; }
        const sorter = t.closest('[data-sort]');
        if (sorter) { sort = sorter.getAttribute('data-sort'); render(); return; }
        // A match that is the movie whose page was already up: the address
        // doesn't change, so the matches are put away here.
        const card = t.closest('a.mvx-poster');
        if (card && search && card.getAttribute('href') === location.hash) {
            ev.preventDefault();
            search = '';
            document.getElementById('mvx-search').value = '';
            onRoute();
        }
    }

    function mount(into) {
        root = into;
        root.innerHTML = `
            <div class="mvx">
                <div class="mvx-top">
                    <a class="back" id="mvx-back" href="#/" hidden>← Movies</a>
                    <span class="mvx-credits" id="mvx-credits" hidden></span>
                    <form class="mvx-search" role="search" onsubmit="return false">
                        <input type="search" id="mvx-search" placeholder="Search movies" aria-label="Search movies" autocomplete="off">
                    </form>
                </div>
                <div id="mvx-view"><div class="mvx-note">Loading…</div></div>
            </div>`;
        const field = document.getElementById('mvx-search');
        let typing;
        field.addEventListener('input', () => {
            clearTimeout(typing);
            typing = setTimeout(() => { search = field.value.trim().toLowerCase(); render(); }, 150);
        });
        root.addEventListener('click', onClick);
        // A movie chosen from the matches: its page, not the matches again.
        window.addEventListener('hashchange', () => {
            if (search && route().movie) { search = ''; field.value = ''; }
            onRoute();
        });
        let resized;
        window.addEventListener('resize', () => { clearTimeout(resized); resized = setTimeout(trimRows, 120); });
        return load();
    }

    window.krevonMoviesApp = { mount, load, refresh, like };
})();
