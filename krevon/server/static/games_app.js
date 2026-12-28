/*
  Games on Watch, in a browser (2026-12-16).

  Until now a watcher's Games was a grid of system cards, then a paged
  grid per system whose box art was cut down to a wide strip, and a popup
  with a game's cover and description; nothing could be done with a game.
  Movies, TV Shows and Music there had become hubs, and Games looked like
  a page from another portal. This is Games in that frame:

    today's game across the top · Rented now · the systems · Recently
    added · a row for each system (a different handful every day) · a
    system's own page (every game, by letter) · a game's own page.

  A game is played on the TVs, not here. What a browser can do is rent
  it for them: Rent claims one of the system's channels and spends a
  game credit, as renting on a TV does, and the game is then waiting on
  that channel (on a TV it is marked at the top of its system's list in
  Games). Check in gives the channel back and erases the saved game on
  the TVs, as checking in on a TV does; inside the refund window the
  credit comes back. A rented game can be put on a TV from here
  (2026-12-17): Play on a TV lists the TVs that play games, and the one
  picked takes the game's channel as it now is and changes to it.

  A row is one line of as many boxes as fit, with "See all" for the rest;
  a system's page is #/system/<slug>/<letter>, a game's #/game/<id>, so
  the browser's Back works through them and returns to where the page was
  scrolled. The search box shows the matching games of every system and
  nothing else.

  Asked of the server:
    GET  /library/games/systems                    the systems
    GET  /library/games?system=&sort=mix&seed=     a system's row for today
    GET  /library/games?sort=added                 Recently added
    GET  /library/games?system=&limit=5000         a system's page
    GET  /library/games?search=                    search
    GET  /library/games?id=                        one game
    GET  /games/rentals                            what is rented now
    GET  /games/rentals/available-slots/<system>   its channels, free and used
    GET  /games/credits/status, /games/credits/rented
    POST /games/rent  {library_entry_id, tune: false}
    POST /games/<rental id>/return
    GET  /games/tvs                                the TVs that play games
    POST /games/<rental id>/send  {tv}             the game onto that TV
  Admin's Games pages (credits, the channels, the rentals' history, a
  system's banner, a game's details) are as they were.
*/
(function () {
    'use strict';

    const RECENT_DAYS = 30;       // Recently added: came into the library within this
    const ROW_LENGTH = 30;        // a system's row for today
    const FIRST_SHOWN = 120;      // a system's page shows this many, then more when asked
    const MORE_SHOWN = 240;
    const SEARCH_MAX = 200;
    const LETTERS = '#ABCDEFGHIJKLMNOPQRSTUVWXYZ'.split('');
    const DAY = Math.floor(Date.now() / 86400000);

    let root = null;
    let SYSTEMS = [];             // {system, label, count, image, slots}
    let FAILED = false;
    let GAMES = {};               // id → game (every game seen so far)
    let MIX = {};                 // system → today's handful
    let RECENT = [];
    let TODAY = null;             // today's game
    let WHOLE = {};               // system → every game of it, A–Z (asked when its page opens)
    let RENTALS = [];             // what is rented now
    let BY_ENTRY = {};            // game id → its rental
    let CREDITS = null;           // the week's game credits
    let PAID = {};                // file names rented this week (renting one again costs nothing)
    let CAN_RENT = true;          // this person's account may rent games (an admin always)
    let search = '';
    let FOUND = null;             // {q, games, total}: the answer to the search as typed
    let SHOWN = {};               // "<system>/<letter>" → how many of it are shown
    let loaded = false;
    let said = null;              // what a game's page says under its buttons: {id, text, bad}
    let asking = null;            // the game whose Check in is being asked about
    let sending = null;           // the game whose "Play on a TV" is choosing a TV
    let TVS = null;               // the TVs that play games ([{id, name, on}]); null: not asked yet
    let toastTimer = null;
    const TRAIL = [];             // the places visited, to know Back from a new place
    const SCROLL = {};            // place → how far down it was

    function esc(s) {
        if (s == null) return '';
        return String(s).replace(/[&<>"']/g,
            c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    }
    function plural(n, one, many) { return `${n} ${n === 1 ? one : many}`; }
    function label(slug) {
        return window.systemDisplayName ? window.systemDisplayName(slug) : String(slug || '').toUpperCase();
    }
    async function getJSON(url) {
        try {
            const r = await fetch(url, { credentials: 'same-origin' });
            return r.ok ? await r.json() : null;
        } catch (_) { return null; }
    }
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
        let box = document.getElementById('gmx-toast');
        if (!box) {
            box = document.createElement('div');
            box.id = 'gmx-toast';
            box.className = 'gmx-toast';
            box.setAttribute('role', 'status');
            document.body.appendChild(box);
        }
        box.textContent = text;
        box.hidden = false;
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => { box.hidden = true; }, 3200);
    }

    // ---- the games -------------------------------------------------------
    function keep(list) {
        (list || []).forEach(g => { if (g && g.id != null) GAMES[g.id] = g; });
        return list || [];
    }
    function titleOf(g) { return g.title || '(untitled)'; }
    function fileOf(g) { return String(g.realpath || '').split(/[\\/]/).pop(); }
    function costOf(g) { return Math.max(1, parseInt(g.ppv_price, 10) || 1); }
    function systemOf(slug) { return SYSTEMS.find(s => s.system === slug) || null; }
    function slotsOf(slug) { const s = systemOf(slug); return s ? s.slots : null; }
    function creditsOn() { return !!CREDITS && CREDITS.enabled !== false; }
    function gameHref(id) { return '#/game/' + encodeURIComponent(id); }
    function systemHref(slug, letter) {
        return '#/system/' + encodeURIComponent(slug) + (letter ? '/' + (letter === '#' ? 'num' : letter) : '');
    }
    function letterOf(g) {
        const c = titleOf(g).trim().charAt(0).toUpperCase();
        return c >= 'A' && c <= 'Z' ? c : '#';
    }

    // ---- cards -----------------------------------------------------------
    function picture(url) {
        return url ? `<img src="${esc(url)}" alt="" loading="lazy" onerror="this.remove()">` : '';
    }
    // `withSystem`: among games of several systems, each says which it is.
    function gameCard(g, withSystem) {
        const rental = BY_ENTRY[g.id];
        const tag = rental ? `<span class="gmx-tag">CH ${esc(rental.slot_channel)}</span>` : '';
        const sub = [g.release_year || '', withSystem ? label(g.system) : ''].filter(Boolean).join(' · ');
        return `
            <a class="gmx-game" href="${gameHref(g.id)}" title="${esc(titleOf(g))}">
                <div class="gmx-art"><span class="word">${esc(titleOf(g))}</span>${picture(g.image_url)}${tag}</div>
                <div class="gmx-cap"><div class="gmx-title">${esc(titleOf(g))}</div><div class="gmx-sub">${esc(sub)}</div></div>
            </a>`;
    }
    // A rental, as the list of rentals gives it (its game may not have
    // been seen yet).
    function rentalCard(r) {
        const g = GAMES[r.library_entry_id] || { id: r.library_entry_id, title: r.title || r.library_title,
                                                 image_url: r.image_url || r.library_image_url, system: r.system };
        return gameCard(g, true);
    }
    function systemCard(s) {
        const free = s.slots ? ` · ${s.slots.available} of ${s.slots.total} channels free` : '';
        return `
            <a class="gmx-system" href="${systemHref(s.system)}" title="${esc(s.label)}">
                <div class="plate"><span class="name">${esc(s.label)}</span>${picture(s.image)}</div>
                ${s.image ? `<div class="label">${esc(s.label)}</div>` : ''}
                <div class="counts">${esc(plural(s.count, 'game', 'games') + free)}</div>
            </a>`;
    }

    // ---- a game's buttons ------------------------------------------------
    // Rented: where it is, and Check in. Not rented: Rent, for an account
    // that may, while its system has a channel free.
    function rentWords(g) {
        if (!creditsOn()) return 'Rent';
        if (PAID[fileOf(g)]) return 'Rent · no credit (rented this week)';
        return `Rent · ${plural(costOf(g), 'credit', 'credits')}`;
    }
    function mainButtons(g, where) {
        const rental = BY_ENTRY[g.id];
        if (rental) {
            let out = `<span class="gmx-on"><span class="dot"></span>On channel ${esc(rental.slot_channel)}</span>`;
            if (where === 'page' && CAN_RENT) {
                if (sending === g.id) {
                    // Which TV: one button each (a TV that is off can't take it).
                    out += (TVS || []).map(tv =>
                        `<button type="button" class="gmx-btn${tv.on ? ' play' : ''}" data-tv="${esc(tv.id)}" data-game="${esc(g.id)}"` +
                        `${tv.on ? '' : ' disabled title="This TV is off"'}>${esc(tv.name)}</button>`).join('') +
                        `<button type="button" class="gmx-btn" data-nosend="${esc(g.id)}">Not now</button>`;
                } else if (asking === g.id) {
                    out += `<button type="button" class="gmx-btn play" data-checkin="${esc(g.id)}">Yes, check it in</button>` +
                           `<button type="button" class="gmx-btn" data-keep="${esc(g.id)}">Keep it</button>`;
                } else {
                    // A TV to put it on, when the server knows one that plays games.
                    if (!TVS || TVS.length) out += `<button type="button" class="gmx-btn play" data-send="${esc(g.id)}">Play on a TV</button>`;
                    out += `<button type="button" class="gmx-btn" data-ask="${esc(g.id)}">Check in</button>`;
                }
            }
            return out;
        }
        if (!CAN_RENT) return '';
        const slots = slotsOf(g.system);
        if (!slots) return '';
        if (slots.available < 1) {
            return `<button type="button" class="gmx-btn" disabled>All ${esc(slots.total)} channels in use</button>`;
        }
        return `<button type="button" class="gmx-btn play" data-rent="${esc(g.id)}" data-where="${where}">${esc(rentWords(g))}</button>`;
    }
    // The line under a game's buttons when nothing else was just said.
    function standing(g) {
        const rental = BY_ENTRY[g.id], name = label(g.system), slots = slotsOf(g.system);
        if (rental) {
            if (sending === g.id) {
                return (TVS && !TVS.some(tv => tv.on)) ? 'None of the TVs that play games is on just now.'
                    : 'Which TV? It changes to the game’s channel; that can take a minute while the TV gets the game.';
            }
            return asking === g.id
                ? 'Checking in gives its channel back and erases the saved game on the TVs.'
                : `Waiting on channel ${rental.slot_channel}. Play on a TV puts it on one; or on a TV, open Games: it is marked at the top of the ${name} list.`;
        }
        if (!CAN_RENT) return 'Your account can’t rent games.';
        if (!slots) return `${name} isn’t set up for renting on this server.`;
        if (slots.available < 1) return `All ${slots.total} ${name} channels are in use. Check a game in to rent another.`;
        const left = creditsOn() ? ` · ${plural(CREDITS.remaining, 'game credit', 'game credits')} left this week` : '';
        return `Games are played on the TVs. ${slots.available} of ${slots.total} ${name} channels free${left}.`;
    }

    // ---- today's game ----------------------------------------------------
    function heroHtml() {
        const g = TODAY;
        if (!g) return '';
        return `
            <section class="gmx-hero">
                <div class="bd soft">${picture(g.image_url)}</div><div class="scrim"></div>
                <div class="in">
                    ${g.image_url ? `<div class="box">${picture(g.image_url)}</div>` : ''}
                    <div class="words">
                        <div class="kick">Today’s game · ${esc(label(g.system))}</div>
                        <div class="title">${esc(titleOf(g))}</div>
                        <div class="meta">${esc(g.release_year || '')}</div>
                        ${g.description ? `<p class="about">${esc(g.description)}</p>` : ''}
                        <div class="gmx-btns">${mainButtons(g, 'top')}<a class="gmx-btn" href="${gameHref(g.id)}">More info</a></div>
                    </div>
                </div>
            </section>`;
    }

    // ---- a game's page ---------------------------------------------------
    function pageHtml(g) {
        const note = said && said.id === g.id ? said : null;
        const more = (MIX[g.system] || []).filter(o => o.id !== g.id).slice(0, 18);
        const name = label(g.system);
        return `
            <section class="gmx-hero page">
                <div class="bd soft">${picture(g.image_url)}</div><div class="scrim"></div>
                <div class="in">
                    ${g.image_url ? `<div class="box">${picture(g.image_url)}</div>` : ''}
                    <div class="words">
                        <div class="kick"><a href="${systemHref(g.system)}" style="color:inherit;text-decoration:none">${esc(name)}</a></div>
                        <div class="title">${esc(titleOf(g))}</div>
                        <div class="meta">${esc(g.release_year || '')}</div>
                        ${g.description ? `<p class="about">${esc(g.description)}</p>` : ''}
                        <div class="gmx-btns">${mainButtons(g, 'page')}</div>
                        <div class="gmx-said${note && note.bad ? ' bad' : ''}" role="status">${esc(note ? note.text : standing(g))}</div>
                    </div>
                </div>
            </section>
            ${more.length ? `<h2 class="gmx-sub-h">More on ${esc(name)}</h2><div class="gmx-grid">${more.map(o => gameCard(o)).join('')}</div>` : ''}`;
    }

    // ---- a system's page -------------------------------------------------
    function systemHtml(s, letter) {
        const all = WHOLE[s.system];
        const head = `
            ${s.image ? `<section class="gmx-hero banner"><div class="bd">${picture(s.image)}</div></section>` : ''}
            <div class="gmx-sys-h"><h1>${esc(s.label)}</h1>
                <span class="n">${esc(plural(s.count, 'game', 'games') + (s.slots ? ` · ${s.slots.available} of ${s.slots.total} channels free` : ''))}</span></div>`;
        if (!all) return head + '<div class="gmx-note">Loading…</div>';
        const has = {};
        all.forEach(g => { has[letterOf(g)] = true; });
        const bar = `<div class="gmx-letters" role="group" aria-label="Games by first letter">
            <button type="button" class="${letter ? '' : 'on'}" data-letter="">All</button>` +
            LETTERS.map(l => `<button type="button" class="${letter === l ? 'on' : ''}" data-letter="${l}"${has[l] ? '' : ' disabled'}>${l}</button>`).join('') +
            '</div>';
        const list = letter ? all.filter(g => letterOf(g) === letter) : all;
        const key = s.system + '/' + (letter || '');
        const shown = Math.min(list.length, SHOWN[key] || FIRST_SHOWN);
        const rest = list.length - shown;
        return head + bar +
            (list.length ? `<div class="gmx-grid">${list.slice(0, shown).map(g => gameCard(g)).join('')}</div>`
                         : '<div class="gmx-note">No games under that letter.</div>') +
            (rest > 0 ? `<div class="gmx-more"><button type="button" class="gmx-btn" data-more="${esc(key)}">Show more (${rest} left)</button></div>` : '');
    }

    // ---- the page --------------------------------------------------------
    // {key, title, kind, items, all}: `all` is where "See all" leads when
    // the row is a handful of something bigger (a system's page).
    function rows() {
        const out = [];
        if (RENTALS.length) out.push({ key: 'rented', title: 'Rented now', kind: 'rentals', items: RENTALS });
        if (SYSTEMS.length > 1) out.push({ key: 'systems', title: 'Systems', kind: 'systems', items: SYSTEMS });
        if (RECENT.length) out.push({ key: 'recent', title: 'Recently added', kind: 'mixed', items: RECENT });
        SYSTEMS.forEach(s => {
            const items = MIX[s.system] || [];
            if (items.length) out.push({ key: 'sys-' + s.system, title: s.label, kind: 'games', items,
                                         all: systemHref(s.system), allWords: `See all ${s.count}` });
        });
        return out;
    }
    function cardsOf(row) {
        if (row.kind === 'rentals') return row.items.map(rentalCard);
        if (row.kind === 'systems') return row.items.map(systemCard);
        return row.items.map(g => gameCard(g, row.kind === 'mixed'));
    }
    function rowHtml(row) {
        const link = row.all
            ? `<a href="${row.all}">${esc(row.allWords)}</a>`
            : `<a href="#/see/${encodeURIComponent(row.key)}" data-if-cut hidden>See all</a>`;
        return `
            <section class="gmx-row" data-row="${esc(row.key)}">
                <div class="gmx-row-h"><h2>${esc(row.title)}</h2>${link}</div>
                <div class="gmx-track${row.kind === 'systems' ? ' wide' : ''}">${cardsOf(row).join('')}</div>
            </section>`;
    }
    // A row is one line: the cards past it are out of sight (and out of
    // the Tab key's way), and "See all" shows while some are.
    function trimRows() {
        if (!root) return;
        root.querySelectorAll('.gmx-row').forEach(box => {
            const cards = Array.from(box.querySelectorAll('.gmx-track > *'));
            if (!cards.length) return;
            cards.forEach(c => { c.style.visibility = ''; });
            const top = cards[0].offsetTop;
            let cut = 0;
            cards.forEach(c => { if (c.offsetTop > top + 2) { c.style.visibility = 'hidden'; cut += 1; } });
            const link = box.querySelector('.gmx-row-h a[data-if-cut]');
            if (link) link.hidden = !cut;
        });
    }
    function route() {
        const h = location.hash || '';
        let m = h.match(/^#\/game\/(.+)$/);
        if (m) return { game: decodeURIComponent(m[1]) };
        m = h.match(/^#\/system\/([^/]+)(?:\/([^/]+))?$/);
        if (m) {
            const l = m[2] ? decodeURIComponent(m[2]).toUpperCase() : '';
            return { system: decodeURIComponent(m[1]), letter: l === 'NUM' ? '#' : (LETTERS.includes(l) ? l : '') };
        }
        m = h.match(/^#\/see\/(.+)$/);
        if (m) return { see: decodeURIComponent(m[1]) };
        return {};
    }
    function creditsHtml() {
        const pill = document.getElementById('gmx-credits');
        if (!pill) return;
        pill.hidden = !creditsOn();
        if (pill.hidden) return;
        const ends = CREDITS.week_ends_at ? new Date(CREDITS.week_ends_at) : null;
        const when = ends && !isNaN(ends) ? ends.toLocaleString([], { weekday: 'long', hour: 'numeric' }) : '';
        pill.innerHTML = `<b>${esc(CREDITS.remaining)}</b> of ${esc(CREDITS.total_allowance)} game ${CREDITS.total_allowance === 1 ? 'credit' : 'credits'} left this week`;
        pill.title = when ? `New credits ${when}` : '';
    }
    const CREDIT_LINE = `<div class="gmx-credit-line">Game cover art, titles, and descriptions powered by
        <a href="https://www.igdb.com/" target="_blank" rel="noopener noreferrer">IGDB.com</a>.</div>`;

    function render() {
        const view = document.getElementById('gmx-view');
        if (!view || !loaded) return;
        creditsHtml();
        const at = route();
        const back = document.getElementById('gmx-back');
        back.hidden = !((at.game || at.system || at.see) && !search);
        if (search) {
            if (!FOUND || FOUND.q !== search) { view.innerHTML = '<div class="gmx-note">Searching…</div>'; return; }
            const n = FOUND.total;
            view.innerHTML = `<h1>${n ? plural(n, 'game', 'games') : 'No games'} matching “${esc(search)}”</h1>` +
                (n ? `<div class="gmx-grid">${FOUND.games.map(g => gameCard(g, true)).join('')}</div>` : '') +
                (n > FOUND.games.length ? `<div class="gmx-note">The first ${FOUND.games.length} are shown. Type more of the name to narrow it down.</div>` : '');
            return;
        }
        if (at.game) {
            const g = GAMES[at.game];
            if (g) { view.innerHTML = pageHtml(g); return; }
            view.innerHTML = '<div class="gmx-note">Loading…</div>';
            return;
        }
        if (at.system) {
            const s = systemOf(at.system);
            if (s) { view.innerHTML = systemHtml(s, at.letter) + CREDIT_LINE; return; }
            back.hidden = true;
        }
        if (at.see) {
            const row = rows().find(r => r.key === at.see);
            if (row) {
                view.innerHTML = `<h1>${esc(row.title)}</h1>` +
                    `<div class="gmx-grid${row.kind === 'systems' ? ' wide' : ''}">${cardsOf(row).join('')}</div>`;
                return;
            }
            back.hidden = true;
        }
        if (!SYSTEMS.length) {
            view.innerHTML = `<div class="gmx-note">${FAILED ? 'The library didn’t answer. Open Games again in a moment.'
                                                              : 'No games in the library yet.'}</div>`;
            return;
        }
        view.innerHTML = heroHtml() + rows().map(rowHtml).join('') + CREDIT_LINE;
        trimRows();
    }

    // What a place needs that isn't here yet: a system's every game, or a
    // game opened straight from a link.
    async function fill() {
        const at = route();
        if (at.system && systemOf(at.system) && !WHOLE[at.system]) {
            const slug = at.system;
            const d = await getJSON(`/library/games?system=${encodeURIComponent(slug)}&limit=5000`);
            WHOLE[slug] = keep((d && d.games) || []);
            if (route().system === slug) { render(); restore(); }
        }
        if (at.game && !GAMES[at.game]) {
            const id = at.game;
            const d = await getJSON(`/library/games?id=${encodeURIComponent(id)}`);
            keep((d && d.games) || []);
            if (route().game !== id) return;
            if (GAMES[id]) { render(); ensureRow(GAMES[id].system); } else {
                document.getElementById('gmx-view').innerHTML = '<div class="gmx-note">That game isn’t in the library.</div>';
            }
        }
    }
    // A game's page lists more of its system: today's handful of it.
    async function ensureRow(slug) {
        if (!slug || MIX[slug]) return;
        const d = await getJSON(`/library/games?system=${encodeURIComponent(slug)}&sort=mix&seed=${DAY}&limit=${ROW_LENGTH}`);
        MIX[slug] = keep((d && d.games) || []);
        const at = route();
        if (at.game && GAMES[at.game] && GAMES[at.game].system === slug) render();
    }

    // Back returns to where the page was; a new place starts at its top.
    let restoreTo = 0;
    function restore() { window.scrollTo(0, restoreTo); }
    function onRoute() {
        const here = location.hash || '#/';
        const was = TRAIL[TRAIL.length - 1];
        if (was !== undefined && was !== here) SCROLL[was] = window.scrollY;
        if (TRAIL.length >= 2 && TRAIL[TRAIL.length - 2] === here) {
            TRAIL.pop();
            restoreTo = SCROLL[here] || 0;
        } else if (was !== here) {
            TRAIL.push(here);
            restoreTo = 0;
        }
        said = null;
        asking = null;
        render();
        restore();
        fill();
    }

    // ---- loading ---------------------------------------------------------
    function takeRentals(answer) {
        RENTALS = ((answer && answer.rentals) || []).filter(r => r && r.library_entry_id != null);
        BY_ENTRY = {};
        RENTALS.forEach(r => { BY_ENTRY[r.library_entry_id] = r; });
    }
    function takePaid(answer) {
        PAID = {};
        ((answer && answer.filenames) || []).forEach(f => { PAID[f] = true; });
    }
    async function slotsFor(slug) {
        // 404: the system has no channels set up for renting.
        const d = await getJSON('/games/rentals/available-slots/' + encodeURIComponent(slug));
        return d && typeof d.total === 'number' ? { total: d.total, used: d.used, available: d.available } : null;
    }
    async function load() {
        const [systems, rentals, credits, paid, recent, picks] = await Promise.all([
            getJSON('/library/games/systems'),
            getJSON('/games/rentals'),
            getJSON('/games/credits/status'),
            getJSON('/games/credits/rented'),
            getJSON(`/library/games?sort=added&limit=${ROW_LENGTH}`),
            // Another order than the rows', or today's game would always be
            // the first box of its system's row.
            getJSON(`/library/games?sort=mix&seed=${DAY + 7}&limit=12`),
        ]);
        FAILED = !systems;
        GAMES = {};
        WHOLE = {};
        const list = Array.isArray(systems) ? systems : [];
        const [slots, mixes] = await Promise.all([
            Promise.all(list.map(s => slotsFor(s.system))),
            Promise.all(list.map(s => getJSON(
                `/library/games?system=${encodeURIComponent(s.system)}&sort=mix&seed=${DAY}&limit=${ROW_LENGTH}`))),
        ]);
        SYSTEMS = list.map((s, i) => ({ system: s.system, label: label(s.system), count: s.game_count || 0,
                                        image: s.image_url || '', slots: slots[i] }))
            .sort((a, b) => a.label.localeCompare(b.label, undefined, { sensitivity: 'base' }));
        MIX = {};
        list.forEach((s, i) => { MIX[s.system] = keep((mixes[i] && mixes[i].games) || []); });
        const cutoff = Date.now() - RECENT_DAYS * 86400000;
        RECENT = keep((recent && recent.games) || []).filter(g => {
            const t = Date.parse(String(g.created_at || '').slice(0, 19).replace(' ', 'T') + 'Z');   // UTC
            return !isNaN(t) && t >= cutoff;
        });
        // Today's game: one with a cover and something said about it.
        const pool = keep((picks && picks.games) || []);
        TODAY = pool.find(g => g.description) || pool[0] || null;
        takeRentals(rentals);
        CREDITS = credits || null;
        takePaid(paid);
        // Renting is for an account that has it (Rent Games); browsing is
        // for everyone.
        const who = window.krevonUser;
        CAN_RENT = !who || who.role === 'admin' || (who.capabilities || []).includes('premium.games.rent');
        loaded = true;
        onRoute();
    }
    // After a rental or a check-in: what is rented, the credits, and how
    // many channels each system has free.
    async function refresh() {
        const [rentals, credits, paid, slots] = await Promise.all([
            getJSON('/games/rentals'), getJSON('/games/credits/status'), getJSON('/games/credits/rented'),
            Promise.all(SYSTEMS.map(s => slotsFor(s.system))),
        ]);
        if (rentals) takeRentals(rentals);
        if (credits) CREDITS = credits;
        if (paid) takePaid(paid);
        SYSTEMS.forEach((s, i) => { s.slots = slots[i]; });
        render();
    }

    let typing = null;
    function onType(value) {
        clearTimeout(typing);
        typing = setTimeout(async () => {
            search = value.trim().toLowerCase();
            if (!search) { FOUND = null; render(); return; }
            render();
            const q = search;
            const d = await getJSON(`/library/games?search=${encodeURIComponent(q)}&limit=${SEARCH_MAX}`);
            if (q !== search) return;                   // more was typed since
            FOUND = { q, games: keep((d && d.games) || []), total: (d && d.total) || 0 };
            render();
        }, 250);
    }

    // ---- what the buttons do ---------------------------------------------
    function say(g, text, bad) {
        said = { id: g.id, text, bad: !!bad };
        if (route().game === String(g.id)) render(); else toast(text);
    }
    async function rent(g, btn, where) {
        btn.disabled = true;
        btn.textContent = 'Renting…';
        // tune: false, so no TV is sent to the channel: it is picked here
        // and played later.
        const r = await send('POST', '/games/rent', { library_entry_id: g.id, tune: false });
        if (!r.ok) {
            const name = label(g.system);
            const why = r.status === 402 ? 'No game credits left this week.'
                : r.status === 403 ? 'Your account can’t rent games.'
                : r.status === 409 ? `All the ${name} channels are in use. Check a game in to rent another.`
                : ((r.data && r.data.detail) || 'That couldn’t be rented just now.');
            await refresh();
            say(g, why, true);
            return;
        }
        const ch = r.data && r.data.slot_channel;
        said = { id: g.id, text: `Rented: it is on channel ${ch}. Play on a TV puts it on one; or on a TV, open Games and it is marked at the top of the ${label(g.system)} list.`, bad: false };
        await refresh();
        if (where !== 'page') location.hash = gameHref(g.id);
    }
    // "Play on a TV": the TVs that play games are asked for (once a
    // page), then the person picks one.
    async function chooseTv(g, btn) {
        btn.disabled = true;
        const d = await getJSON('/games/tvs');
        TVS = (d && d.tvs) || [];
        btn.disabled = false;
        if (!TVS.length) { say(g, 'The server doesn’t know of a TV that plays games.', true); return; }
        sending = g.id;
        asking = null;
        said = null;
        render();
    }
    // The rented game onto that TV: the TV takes the game's channel as it
    // now is (a minute, at worst) and tunes to it.
    async function sendToTv(g, tvId, btn) {
        const rental = BY_ENTRY[g.id];
        const tv = (TVS || []).filter(x => x.id === tvId)[0];
        if (!rental || !tv) return;
        root.querySelectorAll('[data-tv], [data-nosend]').forEach(b => { b.disabled = true; });
        btn.textContent = `Sending to ${tv.name}…`;
        const r = await send('POST', `/games/${encodeURIComponent(rental.id)}/send`, { tv: tv.id });
        sending = null;
        if (!r.ok) {
            await refresh();
            say(g, r.status === 403 ? 'Your account can’t send a game to a TV.'
                : r.status === 409 ? 'That game was checked in.'
                : ((r.data && r.data.detail) || `${tv.name} couldn’t be reached just now.`), true);
            return;
        }
        say(g, `On ${tv.name} now: channel ${rental.slot_channel}.`);
    }
    async function checkIn(g, btn) {
        const rental = BY_ENTRY[g.id];
        if (!rental) return;
        btn.disabled = true;
        btn.textContent = 'Checking in…';
        const r = await send('POST', `/games/${encodeURIComponent(rental.id)}/return`);
        asking = null;
        if (!r.ok) {
            await refresh();
            say(g, r.status === 403 ? 'Your account can’t check a game in.'
                : ((r.data && r.data.detail) || 'That couldn’t be checked in just now.'), true);
            return;
        }
        const back = r.data && r.data.credit_refund && r.data.credit_refund.refunded;
        said = { id: g.id, text: back ? 'Checked in: the credit is back.' : 'Checked in.', bad: false };
        await refresh();
    }

    function onClick(ev) {
        const t = ev.target;
        const pick = (name) => {
            const b = t.closest(`[data-${name}]`);
            const g = b && GAMES[b.getAttribute(`data-${name}`)];
            return g ? { b, g } : null;
        };
        let hit;
        if ((hit = pick('rent'))) { rent(hit.g, hit.b, hit.b.getAttribute('data-where')); return; }
        if ((hit = pick('send'))) { chooseTv(hit.g, hit.b); return; }
        if ((hit = pick('nosend'))) { sending = null; render(); return; }
        const tvBtn = t.closest('[data-tv]');
        if (tvBtn) {
            const g = GAMES[tvBtn.getAttribute('data-game')];
            if (g) sendToTv(g, tvBtn.getAttribute('data-tv'), tvBtn);
            return;
        }
        if ((hit = pick('ask'))) { asking = hit.g.id; sending = null; said = null; render(); return; }
        if ((hit = pick('keep'))) { asking = null; render(); return; }
        if ((hit = pick('checkin'))) { checkIn(hit.g, hit.b); return; }
        const letter = t.closest('[data-letter]');
        if (letter) {
            // The letter is part of the address (Back from a game returns to
            // it) without each letter tried becoming a step of its own.
            const at = route();
            history.replaceState(null, '', systemHref(at.system, letter.getAttribute('data-letter')));
            TRAIL[TRAIL.length - 1] = location.hash;
            render();
            return;
        }
        const more = t.closest('[data-more]');
        if (more) {
            const key = more.getAttribute('data-more');
            SHOWN[key] = (SHOWN[key] || FIRST_SHOWN) + MORE_SHOWN;
            render();
            return;
        }
        // A match that is the game whose page was already up: the address
        // doesn't change, so the matches are put away here.
        const card = t.closest('a.gmx-game, a.gmx-system');
        if (card && search && card.getAttribute('href') === location.hash) {
            ev.preventDefault();
            clearSearch();
            onRoute();
        }
    }
    function clearSearch() {
        search = '';
        FOUND = null;
        clearTimeout(typing);
        const field = document.getElementById('gmx-search');
        if (field) field.value = '';
    }

    function mount(into) {
        root = into;
        root.innerHTML = `
            <div class="gmx">
                <div class="gmx-top">
                    <a class="back" id="gmx-back" href="#/" hidden>← Games</a>
                    <span class="gmx-credits" id="gmx-credits" hidden></span>
                    <form class="gmx-search" role="search" onsubmit="return false">
                        <input type="search" id="gmx-search" placeholder="Search games" aria-label="Search games" autocomplete="off">
                    </form>
                </div>
                <div id="gmx-view"><div class="gmx-note">Loading…</div></div>
            </div>`;
        document.getElementById('gmx-search').addEventListener('input', ev => onType(ev.target.value));
        root.addEventListener('click', onClick);
        // A game chosen from the matches: its page, not the matches again.
        window.addEventListener('hashchange', () => {
            const at = route();
            if (search && (at.game || at.system)) clearSearch();
            onRoute();
        });
        let resized;
        window.addEventListener('resize', () => { clearTimeout(resized); resized = setTimeout(trimRows, 120); });
        return load();
    }

    window.krevonGamesApp = { mount, load, refresh };
})();
