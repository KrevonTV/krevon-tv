// Music on Watch, in a browser (2026-12-16): the Music the TVs and the
// phone have. Until now a browser had a list of artists and an artist's
// page with play buttons (2026-12-13); the TV and the phone had a whole
// Music: a home with what was playing, the Krevon mixes, radio, playlists,
// the person's listening history, search, and words to ask for a mix by.
//
// One page (static/music.html on Watch), its places in the address after
// the #: #/ home, #/artists, #/albums, #/artist/<name>,
// #/album/<artist>/<album>, #/playlists, #/playlist/<id>, #/mixes,
// #/mix/<id>, #/history, #/liked (and #/liked/<kind>), #/search/<words>.
// The browser's Back goes back
// through them, and the music (static/music_player.js: the bar, Now
// playing) plays on while they change.
//
// Everything asked of the server is what the TV's Music asks
// (library/music/*): the same mixes, the same radio, the same playlists
// and history for the person signed in.
(function () {
    'use strict';

    const SEP = '\u001f';              // between an artist and an album in a Recently played ref
    let root = null, view = null;
    let drawn = 0;                     // the page being drawn: a late answer for another is dropped
    const lists = [];                  // the song lists on the page (a row says which and where)
    // What this person likes (static/music_player.js keeps it): a song, an
    // artist, an album or a playlist, marked with + and kept on the server.
    const L = () => window.krevonMusic.liked;
    async function like(kind, about, on, name) {
        const ok = await L().set(kind, about, on);
        toast(ok ? (on ? 'Added to Liked' : 'Removed from Liked') + (name ? ': ' + name : '') : 'Couldn’t change that');
        return ok;
    }
    // The Like button of an artist's, an album's or a playlist's page:
    // [its place among the header's buttons, what it does]. Nothing on a
    // server that keeps no Liked.
    function likeButton(kind, about, name) {
        if (!L().ready()) return null;
        const label = () => L().has(kind, about) ? '✓ Liked' : '＋ Like';
        return [[label(), 'like'], async () => {
            await like(kind, about, !L().has(kind, about), name);
            const b = view.querySelector('[data-act="like"]');
            if (b) b.textContent = label();
        }];
    }

    // ---- small things -----------------------------------------------------
    function esc(x) {
        return String(x == null ? '' : x).replace(/[&<>"']/g,
            c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    }
    function fmt(s) {
        s = Math.max(0, Math.floor(s || 0));
        const m = Math.floor(s / 60), x = s % 60;
        return m + ':' + (x < 10 ? '0' : '') + x;
    }
    function plural(n, one, many) { return n + ' ' + (n === 1 ? one : many); }
    function sized(url, px) { return window.krevonMusic.sized(url, px); }
    function enc(x) { return encodeURIComponent(x == null ? '' : x); }

    async function jget(path) {
        const r = await fetch(path, { headers: { accept: 'application/json' } });
        if (!r.ok) throw new Error(path + ' -> ' + r.status);
        return r.json();
    }
    async function jsend(method, path, body) {
        try {
            const r = await fetch(path, {
                method: method,
                headers: body === undefined ? {} : { 'content-type': 'application/json' },
                body: body === undefined ? undefined : JSON.stringify(body),
            });
            if (!r.ok) return null;
            return await r.json().catch(() => ({ ok: true }));
        } catch (_) { return null; }
    }
    // A whole list, 500 at a time.
    async function fetchAll(path, key) {
        let out = [], total = null;
        const sep = path.indexOf('?') < 0 ? '?' : '&';
        while (out.length < 20000 && (total === null || out.length < total)) {
            const d = await jget(path + sep + 'limit=500&offset=' + out.length);
            const got = d[key] || [];
            if (!got.length) break;
            out = out.concat(got);
            total = typeof d.total === 'number' ? d.total : out.length;
        }
        return out;
    }

    // A song as the queue holds it. `d`: what its list knows that the song
    // doesn't say (an album's songs carry no artist, album or cover).
    function song(t, d) {
        const s = window.krevonMusic.fromServer(t);
        d = d || {};
        if (!s.artist) s.artist = d.artist;
        if (!s.album) s.album = d.album;
        if (!s.cover) s.cover = d.cover || null;
        s.n = t.track_number;
        if (t.position != null) s.position = t.position;
        if (t.plays != null) s.plays = t.plays;
        return s;
    }

    let toastTimer = null;
    function toast(msg) {
        let t = document.getElementById('mx-toast');
        if (!t) {
            t = document.createElement('div');
            t.id = 'mx-toast';
            t.setAttribute('role', 'status');
            document.body.appendChild(t);
        }
        t.textContent = msg;
        t.classList.add('on');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => t.classList.remove('on'), 2600);
    }

    // ---- dialogs ----------------------------------------------------------
    // A small window over the page: `build(box, close)` fills it.
    function dialog(title, build) {
        const back = document.createElement('div');
        back.className = 'mx-back';
        const box = document.createElement('div');
        box.className = 'mx-dialog';
        box.setAttribute('role', 'dialog');
        box.setAttribute('aria-label', title);
        box.innerHTML = '<h2>' + esc(title) + '</h2>';
        back.appendChild(box);
        const close = () => { document.removeEventListener('keydown', onKey); back.remove(); };
        const onKey = ev => { if (ev.key === 'Escape') close(); };
        back.addEventListener('mousedown', ev => { if (ev.target === back) close(); });
        document.addEventListener('keydown', onKey);
        document.body.appendChild(back);
        build(box, close);
        return close;
    }
    // Words asked for (a playlist's name): resolves to them, or null.
    function askWords(title, initial, okLabel) {
        return new Promise(resolve => {
            let done = false;
            const finish = v => { if (!done) { done = true; resolve(v); } };
            const close = dialog(title, (box, shut) => {
                const form = document.createElement('form');
                form.innerHTML = '<input type="text" class="mx-input" maxlength="120" autocomplete="off">' +
                    '<div class="mx-row-end"><button type="button" class="mx-btn sec">Cancel</button>' +
                    '<button type="submit" class="mx-btn">' + esc(okLabel || 'Save') + '</button></div>';
                const input = form.querySelector('input');
                input.value = initial || '';
                form.addEventListener('submit', ev => {
                    ev.preventDefault();
                    const v = input.value.trim();
                    if (!v) return;
                    finish(v); shut();
                });
                form.querySelector('.sec').addEventListener('click', () => { finish(null); shut(); });
                box.appendChild(form);
                setTimeout(() => { input.focus(); input.select(); }, 0);
            });
            // Closed some other way (Escape, a press beside it).
            const watch = new MutationObserver(() => {
                if (!document.querySelector('.mx-back')) { watch.disconnect(); finish(null); }
            });
            watch.observe(document.body, { childList: true });
            void close;
        });
    }
    // Rows to choose between: [[label, note, value]]; resolves to a value or null.
    function choose(title, rows) {
        return new Promise(resolve => {
            let done = false;
            const finish = v => { if (!done) { done = true; resolve(v); } };
            dialog(title, (box, shut) => {
                rows.forEach(r => {
                    const b = document.createElement('button');
                    b.type = 'button';
                    b.className = 'mx-pick';
                    b.innerHTML = '<span>' + esc(r[0]) + '</span><span class="n">' + esc(r[1] || '') + '</span>';
                    b.addEventListener('click', () => { finish(r[2]); shut(); });
                    box.appendChild(b);
                });
            });
            const watch = new MutationObserver(() => {
                if (!document.querySelector('.mx-back')) { watch.disconnect(); finish(null); }
            });
            watch.observe(document.body, { childList: true });
        });
    }

    // Songs into a playlist: a new one, or one of the person's.
    async function addToPlaylist(ids, label) {
        ids = (ids || []).filter(x => x != null);
        if (!ids.length) { toast('Nothing to add'); return; }
        let lists_ = [];
        try { lists_ = ((await jget('/library/music/playlists')) || {}).playlists || []; } catch (_) { lists_ = []; }
        const rows = [['＋ New playlist', 'name it', { fresh: true }]].concat(
            lists_.map(p => [p.name, plural(p.track_count || 0, 'song', 'songs'), { id: p.id, name: p.name }]));
        const what = ids.length === 1 ? '“' + (label || 'this song') + '”' : plural(ids.length, 'song', 'songs');
        const pick = await choose('Add ' + what + ' to…', rows);
        if (!pick) return;
        let pid = pick.id, name = pick.name;
        if (pick.fresh) {
            name = await askWords('Name the playlist', '', 'Create');
            if (!name) return;
            const made = await jsend('POST', '/library/music/playlists', { name: name });
            pid = made && made.playlist && made.playlist.id;
            if (!pid) { toast('Couldn’t make the playlist'); return; }
        }
        const res = await jsend('POST', '/library/music/playlists/' + pid + '/tracks', { entry_ids: ids });
        toast(!res ? 'Couldn’t add to ' + name : res.added ? 'Added to ' + name : 'Already in ' + name);
    }

    // Out of the person's listening history: the song, its album, or
    // everything by its artist; or the artist never picked for them again.
    async function forget(t, done) {
        const rows = [];
        if (t.id != null) rows.push(['This song', t.title, { kind: 'song', entry_id: t.id }]);
        if (t.album && t.artist) rows.push(['The album', t.album, { kind: 'album', artist: t.artist, album: t.album }]);
        if (t.artist) rows.push(['Everything by', t.artist, { kind: 'artist', artist: t.artist }]);
        if (t.artist) rows.push(['Never pick for me', t.artist, { never: t.artist }]);
        const pick = await choose('Take out of your listening history', rows);
        if (!pick) return;
        const res = pick.never
            ? await jsend('POST', '/library/music/never', { artist: pick.never, never: true })
            : await jsend('POST', '/library/music/history/forget', pick);
        toast(!(res && res.ok) ? 'Couldn’t do that'
            : pick.never ? 'Krevon won’t pick ' + pick.never + ' for you' : 'Taken out of your history');
        if (res && res.ok && done) done();
    }

    // ---- playing ----------------------------------------------------------
    function play(songs, i, opts) {
        if (!window.krevonMusic.play(songs, i || 0, opts)) toast('Nothing to play there');
    }
    async function startRadio(kind, ref) {
        toast('Starting a radio…');
        let got = null;
        try { got = await jget('/library/music/radio?limit=40&kind=' + enc(kind) + '&ref=' + enc(ref)); } catch (_) { got = null; }
        const songs = ((got && got.tracks) || []).map(t => song(t));
        if (!songs.some(s => s.uuid)) { toast('Couldn’t start a radio from this'); return; }
        play(songs, 0, { quiet: true });
        toast(got.name || 'Krevon radio');
    }
    // Music asked for in words: "90s punk", "something mellow".
    async function makeMix(words) {
        toast('Making a mix…');
        let got = null, failed = false;
        try { got = await jget('/library/music/ask?limit=40&q=' + enc(words)); } catch (_) { failed = true; }
        const songs = ((got && got.tracks) || []).map(t => song(t));
        if (!songs.some(s => s.uuid)) {
            toast(failed ? 'Couldn’t reach your Krevon server'
                : 'Nothing in your library fits that. Try a kind of music, a decade or an artist');
            return;
        }
        play(songs, 0, { quiet: true });
        toast(got.name || 'Krevon mix');
    }
    // What a card is: its songs, to play it without opening it.
    async function songsOf(kind, ref) {
        if (kind === 'playlist') {
            const d = await jget('/library/music/playlists/' + Number(ref));
            return { songs: (d.tracks || []).map(t => song(t)),
                     recent: { kind: 'playlist', ref: ref, title: d.name, art: d.tracks && d.tracks[0] && d.tracks[0].art } };
        }
        if (kind === 'mix') {
            const d = await jget('/library/music/mixes/' + enc(ref));
            const songs = (d.tracks || []).map(t => song(t));
            return { songs: songs, recent: { kind: 'mix', ref: ref, title: d.name, art: songs[0] && songs[0].cover } };
        }
        const p = String(ref).split(SEP);
        const a = await jget('/library/music/artists/' + enc(p[0]));
        const albums = (a.albums || []).filter(x =>
            kind !== 'album' || (x.album_raw || x.album) === p[1] || x.album === p[1]);
        const songs = [];
        albums.forEach(al => (al.tracks || []).forEach(t =>
            songs.push(song(t, { artist: a.artist, album: al.album, cover: al.album_art_url }))));
        return { songs: songs,
                 recent: kind === 'artist' ? { kind: 'artist', ref: a.artist || a.artist_key, title: a.artist, art: a.poster_url } : null };
    }
    async function playCard(kind, ref, shuffle) {
        let got = null;
        try { got = await songsOf(kind, ref); } catch (_) { got = null; }
        if (!got || !got.songs.some(s => s.uuid)) { toast('Nothing to play there'); return; }
        play(got.songs, 0, { recent: got.recent || undefined, shuffle: !!shuffle });
    }

    // ---- pieces of a page ---------------------------------------------------
    const COLORS = 8;
    function art(url, px, round, i) {
        return '<span class="mx-art b' + ((i || 0) % COLORS) + (round ? ' round' : '') + '">' +
            (url ? '<img alt="" loading="lazy" decoding="async" src="' + esc(sized(url, px || 320)) +
                '" onerror="this.remove()">' : '') + '</span>';
    }
    // A card: opens `href`; `playKind`/`playRef`: its play button.
    function card(o, i) {
        const playBtn = o.playKind
            ? '<button type="button" class="mx-cardplay" data-play="' + esc(o.playKind) + '" data-ref="' + esc(o.playRef) +
              '" title="Play" aria-label="Play ' + esc(o.title) + '">▶</button>' : '';
        return '<a class="mx-card' + (o.round ? ' rnd' : '') + '" href="' + esc(o.href) + '"' +
            (o.radio ? ' data-radio="' + esc(o.radio) + '"' : '') + ' title="' + esc(o.title) + '">' +
            '<span class="mx-cardart">' + art(o.art, 320, o.round, i) + playBtn + '</span>' +
            '<span class="t">' + esc(o.title) + '</span>' +
            (o.meta ? '<span class="m">' + esc(o.meta) + '</span>' : '') + '</a>';
    }
    // A card that leads on (All artists, New playlist): a sign where a cover would be.
    function signCard(sign, title, meta, href, action) {
        return '<a class="mx-card" href="' + esc(href || '#') + '"' + (action ? ' data-do="' + esc(action) + '"' : '') + '>' +
            '<span class="mx-cardart"><span class="mx-art sign">' + esc(sign) + '</span></span>' +
            '<span class="t">' + esc(title) + '</span>' + (meta ? '<span class="m">' + esc(meta) + '</span>' : '') + '</a>';
    }
    // A Krevon mix's card: four of its covers, its number, the K, its name.
    function mixCard(m) {
        const arts = (m.arts && m.arts.length ? m.arts : [null]).concat([null, null, null]).slice(0, 4);
        return '<a class="mx-card mix" href="#/mix/' + enc(m.id) + '" title="' + esc(m.name) + '">' +
            '<span class="mx-cardart"><span class="mx-art collage">' +
            arts.map((u, i) => '<span class="b' + (i % COLORS) + '">' +
                (u ? '<img alt="" loading="lazy" src="' + esc(sized(u, 240)) + '" onerror="this.remove()">' : '') + '</span>').join('') +
            '<em class="ch">MIX ' + esc(m.number) + '</em><em class="km">K</em><b>' + esc(m.name) + '</b></span>' +
            '<button type="button" class="mx-cardplay" data-play="mix" data-ref="' + esc(m.id) + '" title="Play" aria-label="Play ' +
            esc(m.name) + '">▶</button></span>' +
            '<span class="m">' + esc(m.detail || '') + ' · ' + plural(m.track_count || 0, 'song', 'songs') + '</span></a>';
    }
    // A row of cards under a heading: one line of them, as many as fit
    // (2026-12-16: the row scrolled sideways, with a scroll bar under it).
    // `all`: where the whole of it is ("See all"); `whole`: the row holds
    // all there is, so the link shows only while some of it is cut off.
    function rail(title, cards, all, whole) {
        if (!cards.length) return '';
        return '<section class="mx-rail"><div class="mx-rail-h"><h2>' + esc(title) + '</h2>' +
            (all ? '<a href="' + esc(all) + '"' + (whole ? ' data-if-cut hidden' : '') + '>See all</a>' : '') + '</div>' +
            '<div class="mx-rail-track">' + cards.join('') + '</div></section>';
    }
    // The cards of a row that don't fit on its one line are out of sight
    // and out of the Tab key's way; its "See all" shows when some are.
    function trimRails() {
        if (!view) return;
        view.querySelectorAll('.mx-rail').forEach(box => {
            const cards = Array.from(box.querySelectorAll('.mx-rail-track > *'));
            if (!cards.length) return;
            cards.forEach(c => { c.style.visibility = ''; });
            const top = cards[0].offsetTop;
            let cut = 0;
            cards.forEach(c => { if (c.offsetTop > top + 2) { c.style.visibility = 'hidden'; cut += 1; } });
            const link = box.querySelector('.mx-rail-h a[data-if-cut]');
            if (link) link.hidden = !cut;
        });
    }
    function grid(cards) { return '<div class="mx-grid">' + cards.join('') + '</div>'; }

    // A list of songs. `o.numbers`: the song's number instead of its cover;
    // `o.sub`: false leaves the artist and album line out (an album's own
    // list); `o.recent`: what the list is, for Recently played; `o.extra`:
    // [label, fn(song, index)] one more thing in a song's menu; `o.plays`:
    // how often it was heard, beside its length.
    function songList(songs, o) {
        o = o || {};
        const id = lists.length;
        lists.push({ songs: songs, o: o });
        if (!songs.length) return '';
        return '<div class="mx-songs" data-list="' + id + '">' + songs.map((t, i) =>
            '<div class="mx-song' + (t.uuid ? '' : ' off') + '" data-i="' + i + '" data-uuid="' + esc(t.uuid || '') + '" tabindex="0">' +
            (o.numbers ? '<span class="n">' + esc(t.n || (i + 1)) + '</span>'
                       : '<span class="c">' + art(t.cover, 160, false, i) + '</span>') +
            '<span class="w"><span class="t">' + esc(t.title) + '</span>' +
            (o.sub === false ? '' : '<span class="s">' + esc([t.artist, t.album].filter(Boolean).join(' · ')) + '</span>') + '</span>' +
            (o.plays && t.plays ? '<span class="p">' + plural(t.plays, 'play', 'plays') + '</span>' : '') +
            '<span class="d">' + (t.duration ? fmt(t.duration) : '') + '</span>' +
            '<button type="button" class="mx-more" title="More" aria-label="More for ' + esc(t.title) + '">⋯</button>' +
            '</div>').join('') + '</div>';
    }

    let menuEl = null;
    function closeMenu() { if (menuEl) { menuEl.remove(); menuEl = null; } }
    function songMenu(anchor, list, i) {
        closeMenu();
        const t = list.songs[i];
        const items = [
            ['Play next', () => { toast(window.krevonMusic.playNext([t]) ? 'Plays next' : 'Couldn’t add that'); }],
            ['Add to queue', () => { toast(window.krevonMusic.addToQueue([t]) ? 'Added to the queue' : 'Couldn’t add that'); }],
            ['Add to playlist…', () => addToPlaylist([t.id], t.title)],
            ['Start radio', () => startRadio('song', t.id)],
        ];
        if (L().ready() && t.id != null) {
            const isLiked = L().has('song', { entry_id: t.id });
            items.push([isLiked ? 'Remove from Liked' : 'Add to Liked',
                        () => like('song', { entry_id: t.id }, !isLiked, t.title)]);
        }
        if (t.artist) items.push(['Go to artist', () => { location.hash = '#/artist/' + enc(t.artist); }]);
        if (t.artist && t.album) items.push(['Go to album', () => { location.hash = '#/album/' + enc(t.artist) + '/' + enc(t.album); }]);
        if (list.o.extra) items.push([list.o.extra[0], () => list.o.extra[1](t, i)]);
        menuEl = document.createElement('div');
        menuEl.className = 'mx-menu';
        menuEl.setAttribute('role', 'menu');
        items.forEach(it => {
            const b = document.createElement('button');
            b.type = 'button';
            b.setAttribute('role', 'menuitem');
            b.textContent = it[0];
            b.addEventListener('click', () => { closeMenu(); it[1](); });
            menuEl.appendChild(b);
        });
        document.body.appendChild(menuEl);
        const r = anchor.getBoundingClientRect();
        const w = menuEl.offsetWidth, h = menuEl.offsetHeight;
        menuEl.style.left = Math.max(8, Math.min(window.innerWidth - w - 8, r.right - w)) + 'px';
        menuEl.style.top = (r.bottom + h + 8 > window.innerHeight ? Math.max(8, r.top - h - 4) : r.bottom + 4) + 'px';
    }

    // The header of an artist's, an album's, a playlist's or a mix's page.
    function head(o) {
        return '<header class="mx-head">' + art(o.art, 800, o.round, 0) +
            '<div class="i"><div class="k">' + esc(o.kind) + '</div><h1>' + esc(o.title) + '</h1>' +
            (o.subHtml ? '<div class="s">' + o.subHtml + '</div>' : '') +
            (o.about ? '<p class="a">' + esc(o.about) + '</p>' : '') +
            '<div class="mx-btns">' + o.buttons.map(b =>
                '<button type="button" class="mx-btn' + (b[2] ? '' : ' sec') + '" data-act="' + esc(b[1]) + '">' + esc(b[0]) + '</button>').join('') +
            '</div></div></header>';
    }
    function loading(what) { return '<div class="mx-note">' + esc(what || 'Loading…') + '</div>'; }
    function failed(what) { return '<h1>Hmm.</h1><div class="mx-note">' + esc(what) + '</div>'; }

    // Draws a page: `html`, and what its buttons do (`acts`: data-act → fn).
    let acts = {};
    function show(token, html, actions) {
        if (token !== drawn) return false;
        view.innerHTML = html;
        acts = actions || {};
        markPlaying();
        trimRails();
        return true;
    }
    function begin() {
        drawn += 1;
        lists.length = 0;
        acts = {};
        closeMenu();
        return drawn;
    }

    // ---- pages --------------------------------------------------------------
    async function pageHome() {
        const tk = begin();
        if (!view.firstChild) view.innerHTML = loading();
        const get = (path, otherwise) => jget(path).catch(() => otherwise);
        const res = await Promise.all([
            get('/library/music/artists?limit=80', null), get('/library/music/albums?limit=14&sort=newest', null),
            get('/library/music/playlists', { playlists: [] }), get('/library/music/recent', { recent: [] }),
            get('/library/music/mixes', { mixes: [] }), get('/library/music/mixes/new-arrivals?limit=80', null),
            get('/library/music/history?limit=1', null)]);
        const mixes = (res[4] && res[4].mixes) || [];
        const most = mixes.some(m => m.id === 'most-played') ? await get('/library/music/mixes/most-played', null) : null;
        if (tk !== drawn) return;
        const artists = (res[0] && res[0].artists) || [], nArtists = (res[0] && res[0].total) || 0;
        const newest = (res[1] && res[1].albums) || [], nAlbums = (res[1] && res[1].total) || 0;
        const playlists = (res[2] && res[2].playlists) || [];
        const recent = ((res[3] && res[3].recent) || []).slice(0, 15);
        const arrivals = (res[5] && res[5].tracks) || [];
        const h = new Date().getHours();
        const greet = h < 12 ? 'Good morning' : h < 18 ? 'Good afternoon' : 'Good evening';
        let html = '';
        const actions = {};
        if (!res[0] && !res[1]) {
            html += '<h1>' + greet + '</h1>' + loading('The music library didn’t answer. Open Music again in a moment.');
        } else if (!nArtists && !nAlbums) {
            html += '<h1>' + greet + '</h1>' + loading('No music in the library yet. Whoever looks after this Krevon server ' +
                'adds the music folder in Library Admin; it shows up here after the next library scan.');
        }
        if (recent.length) {
            // Pick up where you left off: the last thing played, to play again.
            const it = recent[0];
            html += '<section class="mx-hero">' +
                (it.art ? '<span class="bd" style="background-image:url(&quot;' + esc(sized(it.art, 320)) + '&quot;)"></span>' : '') +
                '<span class="scrim"></span><div class="in">' + art(it.art, 800, it.kind === 'artist', 0) +
                '<div class="w"><div class="k">' + greet + ' · Pick up where you left off</div>' +
                '<div class="t">' + esc(it.title) + '</div><div class="m">' + esc(recentMeta(it)) + '</div>' +
                '<div class="mx-btns"><button type="button" class="mx-btn" data-act="hero-play">▶ Play</button>' +
                '<button type="button" class="mx-btn sec" data-act="hero-shuffle">Shuffle</button>' +
                '<a class="mx-btn sec" href="' + esc(recentHref(it)) + '">Open</a></div></div></div></section>';
            actions['hero-play'] = () => playCard(it.kind, it.ref, false);
            actions['hero-shuffle'] = () => playCard(it.kind, it.ref, true);
            html += rail('Recently played', recent.slice(1).map(recentCard), '#/recent', true);
        } else if (nArtists || nAlbums) {
            html += '<h1>' + greet + '</h1>';
        }
        if (mixes.length) {
            // Today's, and every mix a card away.
            const todays = mixes.filter(m => m.featured);
            html += rail('Krevon mixes', (todays.length ? todays : mixes).slice(0, 6).map(mixCard), '#/mixes');
        }
        // Radio like the artists played lately: songs like theirs.
        const posters = {};
        artists.forEach(a => { posters[String(a.artist || a.artist_key).toLowerCase()] = a.poster_url; });
        const played = [];
        recent.forEach(x => {
            const name = x.kind === 'artist' ? x.ref : x.kind === 'album' ? String(x.ref || '').split(SEP)[0] : '';
            if (name && played.indexOf(name) < 0) played.push(name);
        });
        html += rail('Krevon radio', played.slice(0, 8).map((name, i) => card({
            art: posters[name.toLowerCase()] || null, title: name, meta: 'Songs like theirs', round: true,
            href: '#/artist/' + enc(name), radio: 'artist' + SEP + name }, i)));
        // Just added: the albums of what came in lately.
        const seen = {}, added = [];
        arrivals.forEach(t => {
            const key = (t.artist || '') + SEP + (t.album || '');
            if (!t.album || !t.artist || seen[key]) return;
            seen[key] = true; added.push(t);
        });
        html += rail('Just added', added.slice(0, 14).map(addedCard), '#/added');
        // The songs this person played most this month.
        const mostSongs = ((most && most.tracks) || []).map(t => song(t));
        const heard = (res[6] && res[6].total) || 0, nevers = (res[6] && res[6].never) || 0;
        if (mostSongs.length) {
            html += '<section class="mx-rail"><div class="mx-rail-h"><h2>Your most played</h2>' +
                ((heard || nevers) ? '<a href="#/history">Listening history</a>' : '') + '</div>' +
                songList(mostSongs.slice(0, 5), { recent: { kind: 'mix', ref: 'most-played', title: 'Your most played',
                                                            art: mostSongs[0].cover } }) +
                (mostSongs.length > 5 ? '<a class="mx-morelink" href="#/mix/most-played">All ' + mostSongs.length + '</a>' : '') +
                '</section>';
        } else if (heard || nevers) {
            html += rail('Your listening', [signCard('≡', 'Listening history', plural(heard, 'song', 'songs'), '#/history')]);
        }
        if (artists.length) {
            // Those of what was played lately first, then the library's.
            const lower = played.map(n => n.toLowerCase());
            const first = [], rest = [];
            artists.forEach(a => (lower.indexOf(String(a.artist || a.artist_key).toLowerCase()) >= 0 ? first : rest).push(a));
            html += rail('Artists', first.concat(rest).slice(0, 14).map(artistCard), '#/artists');
        }
        if (playlists.length) {
            html += rail('Your playlists', playlists.slice(0, 14).map(playlistCard), '#/playlists');
        }
        // A mix for each decade (the newest first) and each kind of music
        // (the ones with the most songs first).
        html += rail('Decades', mixes.filter(m => /^decade-/.test(m.id)).sort((a, b) => a.id < b.id ? 1 : -1).map(mixCard),
            '#/mixes', true);
        html += rail('Kinds of music', mixes.filter(m => /^genre-/.test(m.id))
            .sort((a, b) => (b.track_count || 0) - (a.track_count || 0)).map(mixCard), '#/mixes', true);
        if (newest.length) {
            html += rail('Newest releases', newest.map(albumCard), '#/albums/newest');
        }
        show(tk, html, actions);
    }
    function kindName(k) { return k === 'artist' ? 'Artist' : k === 'album' ? 'Album' : k === 'mix' ? 'Krevon mix' : 'Playlist'; }
    function recentMeta(x) {
        if (x.kind !== 'album') return kindName(x.kind);
        const artist = String(x.ref || '').split(SEP)[0];
        return artist ? 'Album · ' + artist : 'Album';
    }
    function recentHref(x) {
        if (x.kind === 'artist') return '#/artist/' + enc(x.ref);
        if (x.kind === 'album') { const p = String(x.ref).split(SEP); return '#/album/' + enc(p[0]) + '/' + enc(p[1] || ''); }
        if (x.kind === 'mix') return '#/mix/' + enc(x.ref);
        return '#/playlist/' + enc(x.ref);
    }
    function recentCard(x, i) {
        return card({ art: x.art, title: x.title, meta: recentMeta(x), round: x.kind === 'artist', href: recentHref(x),
                      playKind: x.kind, playRef: x.ref }, i);
    }
    function addedCard(t, i) {
        return card({ art: t.art, title: t.album, meta: t.artist, href: '#/album/' + enc(t.artist) + '/' + enc(t.album),
                      playKind: 'album', playRef: t.artist + SEP + t.album }, i);
    }
    function artistCard(a, i) {
        const name = a.artist || a.artist_key || 'Unknown';
        return card({ art: a.poster_url, title: name, meta: plural(a.album_count || 0, 'album', 'albums'), round: true,
                      href: '#/artist/' + enc(name), playKind: 'artist', playRef: name }, i);
    }
    function albumCard(a, i) {
        const artist = a.artist || a.artist_key || '';
        return card({ art: a.poster_url, title: a.album || 'Unknown', meta: artist + (a.year ? ' · ' + a.year : ''),
                      href: '#/album/' + enc(artist) + '/' + enc(a.album_raw || a.album),
                      playKind: 'album', playRef: artist + SEP + (a.album_raw || a.album) }, i);
    }
    function playlistCard(p, i) {
        return card({ art: p.poster_url, title: p.name, meta: plural(p.track_count || 0, 'song', 'songs'),
                      href: '#/playlist/' + enc(p.id), playKind: 'playlist', playRef: p.id }, i);
    }

    // The letters a long list holds, to jump by.
    function letterOf(name) {
        let c = String(name || '').trim().charAt(0).toUpperCase();
        if (c.normalize) c = c.normalize('NFD').charAt(0);
        return c >= 'A' && c <= 'Z' ? c : '#';
    }
    function lettered(names, cards) {
        if (cards.length <= 40) return grid(cards);
        const first = {};
        names.forEach((n, i) => { const l = letterOf(n); if (!(l in first)) first[l] = i; });
        const order = ['#'].concat('ABCDEFGHIJKLMNOPQRSTUVWXYZ'.split('')).filter(l => l in first);
        if (order.length < 3) return grid(cards);
        const marked = cards.map((c, i) => {
            const l = order.find(x => first[x] === i);
            return l ? c.replace('<a class="mx-card', '<a id="mx-l-' + (l === '#' ? 'num' : l) + '" class="mx-card') : c;
        });
        return '<div class="mx-letters">' + order.map(l =>
            '<button type="button" data-letter="' + (l === '#' ? 'num' : l) + '">' + l + '</button>').join('') + '</div>' + grid(marked);
    }

    // Everything played lately (Home's row shows one line of it).
    async function pageRecent() {
        const tk = begin();
        view.innerHTML = loading();
        let recent;
        try { recent = ((await jget('/library/music/recent?limit=60')) || {}).recent || []; }
        catch (_) { show(tk, failed('Couldn’t load what was played lately.')); return; }
        show(tk, '<h1>Recently played</h1>' + (recent.length ? grid(recent.map(recentCard))
            : '<div class="mx-note">Nothing yet. What you play will be listed here.</div>'));
    }
    // The albums of what came into the library lately.
    async function pageAdded() {
        const tk = begin();
        view.innerHTML = loading();
        let tracks;
        try { tracks = ((await jget('/library/music/mixes/new-arrivals?limit=1000')) || {}).tracks || []; }
        catch (_) { show(tk, failed('Couldn’t load what was just added.')); return; }
        const seen = {}, added = [];
        tracks.forEach(t => {
            const key = (t.artist || '') + SEP + (t.album || '');
            if (!t.album || !t.artist || seen[key]) return;
            seen[key] = true; added.push(t);
        });
        show(tk, '<h1>Just added</h1><div class="mx-count">' + plural(added.length, 'album', 'albums') + ', the newest first</div>' +
            grid(added.map(addedCard)));
    }

    async function pageArtists() {
        const tk = begin();
        view.innerHTML = loading();
        let all;
        try { all = await fetchAll('/library/music/artists', 'artists'); }
        catch (_) { show(tk, failed('Couldn’t load the artists.')); return; }
        const names = all.map(a => a.artist || a.artist_key || 'Unknown');
        show(tk, '<h1>Artists</h1><div class="mx-count">' + plural(all.length, 'artist', 'artists') + '</div>' +
            lettered(names, all.map(artistCard)));
    }

    function albumSort() {
        try { return localStorage.getItem('krevon.music.albumSort') === 'newest' ? 'newest' : 'name'; } catch (_) { return 'name'; }
    }
    async function pageAlbums() {
        const tk = begin();
        view.innerHTML = loading();
        const sort = albumSort();
        let all;
        try { all = await fetchAll('/library/music/albums?sort=' + sort, 'albums'); }
        catch (_) { show(tk, failed('Couldn’t load the albums.')); return; }
        const names = all.map(a => a.album || 'Unknown');
        const cards = all.map(albumCard);
        const pick = (to, label) => '<button type="button" class="mx-btn' + (sort === to ? '' : ' sec') + '" data-act="sort-' + to + '">' + label + '</button>';
        const setSort = to => () => {
            if (albumSort() === to) return;
            try { localStorage.setItem('krevon.music.albumSort', to); } catch (_) { /* this page only */ }
            pageAlbums();
        };
        show(tk, '<h1>Albums</h1><div class="mx-btns">' + pick('name', 'A–Z') + pick('newest', 'Newest first') +
            '<span class="mx-count">' + plural(all.length, 'album', 'albums') + '</span></div>' +
            // By letter only while they are in that order.
            (sort === 'name' ? lettered(names, cards) : grid(cards)),
            { 'sort-name': setSort('name'), 'sort-newest': setSort('newest') });
    }

    async function pageArtist(name) {
        const tk = begin();
        view.innerHTML = loading();
        let d;
        try { d = await jget('/library/music/artists/' + enc(name)); }
        catch (_) { show(tk, failed('Couldn’t load ' + name + '.')); return; }
        const who = d.artist || d.artist_key || name;
        // "1994–2023 · Punk, Pop Punk · 12 albums · 4 singles · 140 songs".
        const facts = [];
        if (d.years && d.years[0]) facts.push(d.years[0] === d.years[1] ? String(d.years[0]) : d.years[0] + '–' + d.years[1]);
        if (d.genres && d.genres.length) facts.push(d.genres.slice(0, 3).join(', '));
        [['album', 'album', 'albums'], ['single', 'single', 'singles'], ['ep', 'EP', 'EPs']].forEach(k => {
            const n = (d.albums || []).filter(al => (al.kind || 'album') === k[0]).length;
            if (n) facts.push(plural(n, k[1], k[2]));
        });
        facts.push(plural(d.track_count || 0, 'song', 'songs'));
        const allSongs = [];
        (d.albums || []).forEach(al => (al.tracks || []).forEach(t =>
            allSongs.push(song(t, { artist: d.artist, album: al.album, cover: al.album_art_url }))));
        const recent = { kind: 'artist', ref: who, title: d.artist, art: d.poster_url };
        const albumCards = list => list.map((al, i) => {
            const n = (al.tracks || []).length;
            const what = al.kind === 'single' ? 'Single' : al.kind === 'ep' ? 'EP · ' + plural(n, 'song', 'songs') : plural(n, 'song', 'songs');
            return card({ art: al.album_art_url, title: al.album, meta: (al.year ? al.year + ' · ' : '') + what,
                          href: '#/album/' + enc(who) + '/' + enc(al.album_raw || al.album),
                          playKind: 'album', playRef: who + SEP + (al.album_raw || al.album) }, i);
        });
        const full = (d.albums || []).filter(al => !al.kind || al.kind === 'album');
        const small = (d.albums || []).filter(al => al.kind && al.kind !== 'album');
        const liking = likeButton('artist', { artist: who }, d.artist);
        const html = head({ art: d.poster_url, round: true, kind: 'Artist', title: d.artist, subHtml: esc(facts.join(' · ')),
                            about: d.description,
                            buttons: [['▶ Play', 'play', true], ['Shuffle', 'shuffle'], ['Radio', 'radio']].concat(liking ? [liking[0]] : []) }) +
            '<div id="mx-most"></div>' +
            (full.length ? '<h2>Albums</h2>' + grid(albumCards(full)) : '') +
            (small.length ? '<h2>Singles &amp; EPs</h2>' + grid(albumCards(small)) : '') +
            '<div id="mx-like"></div>';
        if (!show(tk, html, {
            play: () => play(allSongs, 0, { recent: recent }),
            shuffle: () => play(allSongs, 0, { recent: recent, shuffle: true }),
            radio: () => startRadio('artist', who),
            forget: () => forget({ artist: who }, () => pageArtist(name)),
            like: liking ? liking[1] : undefined,
        })) return;
        // The songs of theirs this person plays most.
        jget('/library/music/artists/' + enc(who) + '/most-played?limit=5').then(got => {
            const songs = ((got && got.tracks) || []).map(t => song(t)).slice(0, 5);
            const box = document.getElementById('mx-most');
            if (!songs.length || tk !== drawn || !box) return;
            box.innerHTML = '<h2>Your most played</h2>' + songList(songs, { recent: recent });
            // Not for them after all: their plays of this artist out of what is kept.
            const btns = view.querySelector('.mx-head .mx-btns');
            if (btns) btns.insertAdjacentHTML('beforeend', '<button type="button" class="mx-btn sec" data-act="forget">Take out of my history</button>');
            markPlaying();
        }).catch(() => {});
        // Artists like them: whose songs the server's radio plays beside theirs.
        jget('/library/music/radio?limit=80&kind=artist&ref=' + enc(who)).then(got => {
            const own = String(d.artist || '').toLowerCase(), seen = {}, like = [];
            ((got && got.tracks) || []).forEach(t => {
                const a = String(t.artist || ''), k = a.toLowerCase();
                if (!a || k === own || seen[k]) return;
                seen[k] = true; like.push(t);
            });
            const box = document.getElementById('mx-like');
            if (like.length < 3 || tk !== drawn || !box) return;
            box.innerHTML = rail('More like ' + d.artist, like.slice(0, 10).map((t, i) => card({
                art: t.art, title: t.artist, round: true, href: '#/artist/' + enc(t.artist) }, i)));
            trimRails();
        }).catch(() => {});
    }

    async function pageAlbum(artist, album) {
        const tk = begin();
        view.innerHTML = loading();
        let d;
        try { d = await jget('/library/music/artists/' + enc(artist)); }
        catch (_) { show(tk, failed('Couldn’t load that album.')); return; }
        const al = (d.albums || []).filter(x => (x.album_raw || x.album) === album || x.album === album)[0] || (d.albums || [])[0];
        if (!al) { show(tk, failed('That album isn’t in the library.')); return; }
        const who = d.artist || d.artist_key || artist;
        const songs = (al.tracks || []).map(t => song(t, { artist: d.artist, album: al.album, cover: al.album_art_url }));
        const long = songs.reduce((n, t) => n + (t.duration || 0), 0);
        const sub = '<a href="#/artist/' + enc(who) + '">' + esc(d.artist) + '</a>' + esc((al.year ? ' · ' + al.year : '') +
            ' · ' + plural(songs.length, 'song', 'songs') + (long >= 60 ? ' · ' + Math.round(long / 60) + ' min' : ''));
        const liking = likeButton('album', { artist: who, album: al.album_raw || al.album }, al.album);
        show(tk, head({ art: al.album_art_url, kind: al.kind === 'single' ? 'Single' : al.kind === 'ep' ? 'EP' : 'Album',
                        title: al.album, subHtml: sub,
                        buttons: [['▶ Play', 'play', true], ['Shuffle', 'shuffle'], ['Add to playlist', 'add'], ['Radio', 'radio']]
                            .concat(liking ? [liking[0]] : []) }) +
            songList(songs, { numbers: true, sub: false }), {
            play: () => play(songs, 0),
            shuffle: () => play(songs, 0, { shuffle: true }),
            add: () => addToPlaylist(songs.map(t => t.id), al.album),
            radio: () => startRadio('album', (d.artist_key || d.artist) + SEP + (al.album_raw || al.album)),
            like: liking ? liking[1] : undefined,
        });
    }

    async function newPlaylist() {
        const name = await askWords('Name the playlist', '', 'Create');
        if (!name) return;
        const made = await jsend('POST', '/library/music/playlists', { name: name });
        const pid = made && made.playlist && made.playlist.id;
        if (!pid) { toast('Couldn’t make the playlist'); return; }
        location.hash = '#/playlist/' + enc(pid);
    }
    async function pagePlaylists() {
        const tk = begin();
        view.innerHTML = loading();
        let data;
        try { data = await jget('/library/music/playlists'); }
        catch (_) { show(tk, failed('Couldn’t load the playlists.')); return; }
        const all = data.playlists || [];
        show(tk, '<h1>Playlists</h1>' + grid(all.map(playlistCard).concat(
            [signCard('＋', 'New playlist', 'Name it', '#/playlists', 'new-playlist')])) +
            (all.length ? '' : '<div class="mx-note">No playlists yet. Make one here, or add a song or an album to a new one from its page.</div>'));
    }
    async function pagePlaylist(pid) {
        const tk = begin();
        view.innerHTML = loading();
        let d;
        try { d = await jget('/library/music/playlists/' + Number(pid)); }
        catch (_) { show(tk, failed('Couldn’t load that playlist.')); return; }
        const songs = (d.tracks || []).map(t => song(t));
        const cover = songs[0] && songs[0].cover;
        const recent = { kind: 'playlist', ref: pid, title: d.name, art: cover };
        const long = songs.reduce((n, t) => n + (t.duration || 0), 0);
        const liking = likeButton('playlist', { playlist_id: Number(pid) }, d.name);
        show(tk, head({ art: cover, kind: 'Playlist', title: d.name,
                        subHtml: esc(plural(songs.length, 'song', 'songs') + (long >= 60 ? ' · ' + Math.round(long / 60) + ' min' : '')),
                        buttons: [['▶ Play', 'play', true], ['Shuffle', 'shuffle'], ['Radio', 'radio']]
                            .concat(liking ? [liking[0]] : [], [['Rename', 'rename'], ['Delete', 'delete']]) }) +
            (songs.length ? songList(songs, { recent: recent, extra: ['Take out of this playlist', async t => {
                const ok = await jsend('DELETE', '/library/music/playlists/' + Number(pid) + '/tracks/' + t.position);
                if (!ok) { toast('Only the playlist’s owner can change it'); return; }
                pagePlaylist(pid);
            }] }) : '<div class="mx-note">Empty. Add songs from an album’s page or a song’s ⋯ menu.</div>'), {
            play: () => play(songs, 0, { recent: recent }),
            shuffle: () => play(songs, 0, { recent: recent, shuffle: true }),
            radio: () => startRadio('playlist', pid),
            like: liking ? liking[1] : undefined,
            rename: async () => {
                const name = await askWords('Rename the playlist', d.name, 'Save');
                if (!name || name === d.name) return;
                const ok = await jsend('PUT', '/library/music/playlists/' + Number(pid), { name: name });
                if (!ok) { toast('Only the playlist’s owner can change it'); return; }
                pagePlaylist(pid);
            },
            delete: async () => {
                const sure = await choose('Delete “' + d.name + '”?', [['Delete the playlist', 'its songs stay in the library', true], ['Keep it', '', false]]);
                if (!sure) return;
                const ok = await jsend('DELETE', '/library/music/playlists/' + Number(pid));
                if (!ok) { toast('Only the playlist’s owner can delete it'); return; }
                toast('Deleted “' + d.name + '”');
                location.hash = '#/playlists';
            },
        });
    }

    // Liked: what this person marked with +, the newest first: songs,
    // playlists, albums and artists, all together or one kind (`only`).
    // Together, each kind of card is one line with "See all" for the rest.
    const LIKED_KINDS = [['songs', 'Songs'], ['playlists', 'Playlists'], ['albums', 'Albums'], ['artists', 'Artists']];
    async function pageLiked(only) {
        const tk = begin();
        if (!view.querySelector('.mx-liked')) view.innerHTML = loading();
        const d = await L().load(true);
        if (tk !== drawn) return;
        if (!d) { show(tk, failed('Couldn’t load what you like.')); return; }
        const songs = (d.songs || []).map(t => song(t));
        const sets = { songs: songs, playlists: d.playlists || [], albums: d.albums || [], artists: d.artists || [] };
        const has = LIKED_KINDS.filter(k => sets[k[0]].length);
        if (!has.some(k => k[0] === only)) only = '';
        const counts = [plural(songs.length, 'song', 'songs'), plural(sets.playlists.length, 'playlist', 'playlists'),
                        plural(sets.albums.length, 'album', 'albums'), plural(sets.artists.length, 'artist', 'artists')]
            .filter(x => x.charAt(0) !== '0');
        const kept = window.scrollY;
        let html = '<div class="mx-liked"><h1>Liked</h1>';
        if (!has.length) {
            show(tk, html + '<div class="mx-note">Nothing liked yet. ＋ in the player’s bar likes the song playing; ' +
                'an artist’s, an album’s and a playlist’s page have Like.</div></div>');
            return;
        }
        html += '<div class="mx-count">' + esc(counts.join(' · ')) + ', the newest first</div>';
        const actions = {};
        // One kind at a time, or all of them; then what plays the songs.
        if (has.length > 1) {
            html += '<div class="mx-btns mx-kinds">' + [['', 'All']].concat(has).map(k =>
                '<a class="mx-btn' + (only === k[0] ? '' : ' sec') + '" href="#/liked' + (k[0] ? '/' + k[0] : '') + '"' +
                (only === k[0] ? ' aria-current="true"' : '') + '>' + k[1] + '</a>').join('') + '</div>';
        }
        const playRow = '<div class="mx-btns"><button type="button" class="mx-btn" data-act="play">▶ Play</button>' +
            '<button type="button" class="mx-btn sec" data-act="shuffle">Shuffle</button></div>';
        if (songs.length && (!only || only === 'songs')) {
            actions.play = () => play(songs, 0, { quiet: true });
            actions.shuffle = () => play(songs, 0, { quiet: true, shuffle: true });
        }
        const cards = { playlists: sets.playlists.map(playlistCard), albums: sets.albums.map(albumCard),
                        artists: sets.artists.map(artistCard) };
        ['playlists', 'albums', 'artists'].forEach(k => {
            if (!cards[k].length || (only && only !== k)) return;
            const title = k.charAt(0).toUpperCase() + k.slice(1);
            html += only ? grid(cards[k]) : rail(title, cards[k], '#/liked/' + k, true);
        });
        if (songs.length && (!only || only === 'songs')) {
            html += (only || has.length < 2 ? '' : '<h2>Songs</h2>') + playRow + songList(songs, { quiet: true });
        }
        show(tk, html + '</div>', actions);
        window.scrollTo(0, kept);
    }

    async function pageMixes() {
        const tk = begin();
        view.innerHTML = loading();
        let mixes;
        try { mixes = ((await jget('/library/music/mixes')) || {}).mixes || []; }
        catch (_) { show(tk, failed('Couldn’t load the mixes.')); return; }
        show(tk, '<h1>Krevon mixes</h1><div class="mx-count">Made from your library; today’s are on Music’s first page.</div>' +
            grid(mixes.map(mixCard)));
    }
    async function pageMix(id) {
        const tk = begin();
        view.innerHTML = loading();
        let d;
        try { d = await jget('/library/music/mixes/' + enc(id)); }
        catch (_) { show(tk, failed('Couldn’t load that mix.')); return; }
        const songs = (d.tracks || []).map(t => song(t));
        const cover = songs[0] && songs[0].cover;
        const recent = { kind: 'mix', ref: id, title: d.name, art: cover };
        const long = songs.reduce((n, t) => n + (t.duration || 0), 0);
        show(tk, head({ art: cover, kind: 'Krevon mix', title: d.name,
                        subHtml: esc([d.detail, plural(songs.length, 'song', 'songs'), long >= 60 ? Math.round(long / 60) + ' min' : '']
                            .filter(Boolean).join(' · ')),
                        buttons: [['▶ Play', 'play', true], ['Shuffle', 'shuffle']] }) +
            (songs.length ? songList(songs, { recent: recent }) : '<div class="mx-note">That mix is empty.</div>'), {
            play: () => play(songs, 0, { recent: recent }),
            shuffle: () => play(songs, 0, { recent: recent, shuffle: true }),
        });
    }

    // What this person heard, the last heard first: their radio, their
    // mixes and "Your most played" go by it.
    async function pageHistory() {
        const tk = begin();
        if (!view.querySelector('.mx-history')) view.innerHTML = loading();
        let d;
        try { d = await jget('/library/music/history?limit=200'); }
        catch (_) { show(tk, failed('Couldn’t load your listening history.')); return; }
        let never = [];
        try { never = ((await jget('/library/music/never')) || {}).artists || []; } catch (_) { never = []; }
        const songs = (d.history || []).map(t => song(t));
        const kept = window.scrollY;
        show(tk, '<div class="mx-history"><h1>Listening history</h1><div class="mx-count">' + (songs.length
            ? 'Your radio, your mixes and “Your most played” go by these. A song’s ⋯ menu takes it, its album or its artist out.'
            : 'Nothing is kept. The songs you play will be listed here.') + '</div>' +
            songList(songs, { plays: true, quiet: true, extra: ['Take out of my history…', t => forget(t, pageHistory)] }) +
            (never.length ? '<h2>Never picked for you</h2><div class="mx-count">Krevon radio and the mixes leave these artists out.</div>' +
                '<div class="mx-nevers">' + never.map((a, i) =>
                    '<div class="mx-never"><span>' + esc(a.artist) + '</span><button type="button" class="mx-btn sec" data-act="allow-' + i +
                    '">Allow again</button></div>').join('') + '</div>' : '') + '</div>',
            never.reduce((o, a, i) => {
                o['allow-' + i] = async () => {
                    const res = await jsend('POST', '/library/music/never', { artist: a.artist, never: false });
                    toast(res && res.ok ? 'Krevon may pick ' + a.artist + ' again' : 'Couldn’t change that');
                    if (res && res.ok) pageHistory();
                };
                return o;
            }, {}));
        window.scrollTo(0, kept);
    }

    // ---- podcasts (2026-12-17) ----------------------------------------------
    // The shows a person follows, their episodes and their place in each
    // are the server's (GET /library/music/podcasts and the routes under
    // it). An episode plays in the bar like a song; its audio and its
    // show's picture come by way of the server.
    const POD = '/library/music/podcasts';
    function podLength(seconds) {
        const m = Math.round((seconds || 0) / 60);
        if (m < 60) return Math.max(1, m) + ' min';
        return m % 60 ? Math.floor(m / 60) + ' hr ' + (m % 60) + ' min' : (m / 60) + ' hr';
    }
    function podDay(stamp) {
        const d = stamp ? new Date(String(stamp).replace(' ', 'T') + 'Z') : null;
        return d && !isNaN(d) ? d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) : '';
    }
    // An episode as the bar's queue holds it.
    function episodeSong(e, show) {
        return { podcast: e.id, show: e.show_id, title: e.title, artist: show.title || e.show_title || '', album: '',
                 cover: show.art || e.art || null, duration: e.duration, start: e.started ? e.position : 0 };
    }
    // One episode's row. `withShow`: it says which show it is (and shows its picture).
    function episodeRow(e, i, withShow) {
        const left = e.started && e.duration ? podLength(Math.max(0, e.duration - e.position)) + ' left'
            : (e.duration ? podLength(e.duration) : '');
        const line = [podDay(e.published_at), left, e.played ? 'Played' : ''].filter(Boolean).join(' · ');
        const bar = e.started && e.duration
            ? '<span class="mx-ep-bar"><span style="width:' + Math.min(100, Math.round(e.position / e.duration * 100)) + '%"></span></span>' : '';
        return '<div class="mx-ep' + (e.played ? ' played' : '') + '">' +
            (withShow ? art(e.art, 160, false, i) : '') +
            '<button type="button" class="mx-ep-main" data-act="ep-' + i + '" title="Play">' +
            (withShow && e.show_title ? '<span class="sh">' + esc(e.show_title) + '</span>' : '') +
            '<span class="t">' + esc(e.title) + '</span><span class="m">' + esc(line) + '</span>' + bar + '</button>' +
            '<button type="button" class="mx-btn sec mx-ep-mark" data-act="epm-' + i + '">' +
            (e.played ? 'Not played' : 'Played') + '</button></div>';
    }
    // What the rows' buttons do: play from that episode (in a show's own
    // list the newer ones follow it), and mark it played or not.
    function episodeActs(actions, list, show, again, wholeShow) {
        list.forEach((e, i) => {
            actions['ep-' + i] = () => {
                const from = wholeShow ? list.slice(0, i + 1).reverse() : [e];
                play(from.map(x => episodeSong(x, show || {})), 0, { quiet: true });
            };
            actions['epm-' + i] = async () => {
                const res = await jsend('POST', POD + '/place', { episode_id: e.id, position: 0, played: !e.played });
                if (!res) { toast('Couldn’t change that'); return; }
                again();
            };
        });
        return actions;
    }

    async function pagePodcasts(all) {
        const tk = begin();
        if (!view.querySelector('.mx-pods')) view.innerHTML = loading();
        let d;
        try { d = await jget(POD); } catch (_) { show(tk, failed('Couldn’t load your podcasts.')); return; }
        const shows = d.shows || [], going = d.continue || [], fresh = (d.new || []).slice(0, 20);
        const kept = window.scrollY;
        const cards = shows.map((s, i) => card({ href: '#/podcast/' + enc(s.id), title: s.title, art: s.art,
            meta: s.unplayed ? s.unplayed + ' to play' : 'All played' }, i));
        const find = '<div class="mx-btns"><a class="mx-btn" href="#/podcasts/find">Find a show</a></div>';
        if (all) {
            // "See all" from Your shows: every show, a grid.
            show(tk, '<div class="mx-pods"><h1>Your shows</h1><div class="mx-count">' + plural(shows.length, 'show', 'shows') +
                '</div><div class="mx-grid">' + cards.join('') + '</div></div>');
            return;
        }
        if (!shows.length && !going.length) {
            show(tk, '<div class="mx-pods"><h1>Podcasts</h1><div class="mx-note">No podcasts yet. Find a show by name, pick one ' +
                'of the suggestions, or paste a feed’s address, and its episodes are here on every screen of yours.</div>' + find + '</div>');
            return;
        }
        const list = going.concat(fresh);
        const actions = episodeActs({}, list, null, () => pagePodcasts(), false);
        show(tk, '<div class="mx-pods"><h1>Podcasts</h1>' + find +
            (going.length ? '<h2>Continue</h2><div class="mx-eps">' + going.map((e, i) => episodeRow(e, i, true)).join('') + '</div>' : '') +
            rail('Your shows', cards, '#/podcasts/shows', true) +
            (fresh.length ? '<h2>New episodes</h2><div class="mx-eps">' +
                fresh.map((e, i) => episodeRow(e, going.length + i, true)).join('') + '</div>' : '') + '</div>', actions);
        window.scrollTo(0, kept);
    }

    async function pagePodcast(id) {
        const tk = begin();
        if (!view.querySelector('.mx-pod')) view.innerHTML = loading();
        let d;
        try { d = await jget(POD + '/shows/' + enc(id) + '?limit=300'); }
        catch (_) { show(tk, failed('Couldn’t load this show.')); return; }
        const eps = d.episodes || [];
        const next = eps.filter(e => e.started)[0] || eps.filter(e => !e.played)[0] || eps[0];
        const kept = window.scrollY;
        const actions = episodeActs({
            'pod-play': () => { if (next) actions['ep-' + eps.indexOf(next)](); },
            'pod-follow': async () => {
                const res = d.following ? await jsend('POST', POD + '/unfollow', { show_id: d.id })
                    : await jsend('POST', POD + '/follow', { feed_url: d.feed_url });
                if (!res) { toast('Couldn’t change that'); return; }
                if (d.following) { toast('No longer following ' + d.title); location.hash = '#/podcasts'; } else pagePodcast(id);
            },
        }, eps, d, () => pagePodcast(id), true);
        show(tk, '<div class="mx-pod">' + head({
            kind: 'Podcast', title: d.title, art: d.art, about: d.description,
            subHtml: esc([d.author, plural(d.total || eps.length, 'episode', 'episodes')].filter(Boolean).join(' · ')),
            buttons: [[next && next.started ? '▶ Resume' : '▶ Play', 'pod-play', true],
                      [d.following ? '✓ Following' : 'Follow', 'pod-follow', false]],
        }) + (d.problem ? '<div class="mx-count">New episodes couldn’t be looked for: ' + esc(d.problem) + '</div>' : '') +
            '<div class="mx-eps">' + eps.map((e, i) => episodeRow(e, i, false)).join('') + '</div></div>', actions);
        window.scrollTo(0, kept);
    }

    // Finding a show: a name asks the directory, an address follows the
    // feed there; with nothing typed, the shows to try.
    async function pagePodcastFind(q) {
        const tk = begin();
        q = (q || '').trim();
        const address = /^(https?|feed):\/\//i.test(q);
        if (!view.querySelector('.mx-podfind')) view.innerHTML = loading();
        let found = [], said = '';
        try {
            if (q && !address) found = ((await jget(POD + '/search?q=' + enc(q))) || {}).results || [];
            else if (!q) found = ((await jget(POD + '/suggestions')) || {}).results || [];
        } catch (_) { said = 'The podcast directory didn’t answer.'; }
        if (q && !address && !found.length && !said) said = 'No show of that name.';
        const actions = {
            'pod-go': () => {
                const typed = (view.querySelector('#mx-pod-q') || {}).value || '';
                location.hash = '#/podcasts/find' + (typed.trim() ? '/' + enc(typed.trim()) : '');
            },
            'pod-address': async () => {
                toast('Reading the feed…');
                const res = await jsend('POST', POD + '/follow', { feed_url: q });
                if (res && res.show) location.hash = '#/podcast/' + enc(res.show.id);
                else toast('That address isn’t a podcast feed, or it didn’t answer.');
            },
        };
        found.forEach((f, i) => {
            actions['podf-' + i] = async () => {
                const res = await jsend('POST', POD + '/follow', { feed_url: f.feed_url, found: {
                    apple_id: f.apple_id, author: f.author, image_url: f.image_url, genres: f.genres || [] } });
                if (!res || !res.show) { toast('Couldn’t follow “' + f.title + '” just now.'); return; }
                toast('Following ' + f.title);
                pagePodcastFind(q);
            };
        });
        const rows = found.map((f, i) =>
            '<div class="mx-ep">' + art(f.art, 160, false, i) + '<div class="mx-ep-main"><span class="t">' + esc(f.title) + '</span>' +
            '<span class="m">' + esc([f.author, f.category].filter(Boolean).join(' · ')) + '</span></div>' +
            (f.following ? '<a class="mx-btn sec mx-ep-mark" href="#/podcast/' + enc(f.show_id) + '">✓ Following</a>'
                : '<button type="button" class="mx-btn mx-ep-mark" data-act="podf-' + i + '">Follow</button>') + '</div>').join('');
        show(tk, '<div class="mx-podfind"><h1>Find a show</h1>' +
            '<div class="mx-btns mx-podq"><input id="mx-pod-q" type="search" class="p-input" autocomplete="off" ' +
            'placeholder="A show’s name, or a feed’s address" value="' + esc(q) + '">' +
            '<button type="button" class="mx-btn" data-act="pod-go">Search</button></div>' +
            (address ? '<div class="mx-btns"><button type="button" class="mx-btn" data-act="pod-address">Follow the show at this address</button></div>' : '') +
            (said ? '<div class="mx-note">' + esc(said) + '</div>' : '') +
            (rows ? '<h2>' + (q ? 'Shows named “' + esc(q) + '”' : 'Shows to try') + '</h2><div class="mx-eps">' + rows + '</div>' : '') +
            '</div>', actions);
        const box = view.querySelector('#mx-pod-q');
        if (box) {
            box.addEventListener('keydown', ev => { if (ev.key === 'Enter') actions['pod-go'](); });
            if (!q) box.focus();
        }
    }

    async function pageSearch(q) {
        const tk = begin();
        const field = root.querySelector('.mx-search input');
        if (field && field.value !== q && document.activeElement !== field) field.value = q;
        if (!q.trim()) { show(tk, '<h1>Search</h1><div class="mx-note">Type an artist, an album or a song above.</div>'); return; }
        view.innerHTML = loading('Searching…');
        let data;
        try { data = await jget('/library/music/search?q=' + enc(q) + '&limit=40'); }
        catch (_) { show(tk, failed('The search didn’t answer.')); return; }
        const artists = data.artists || [], albums = data.albums || [];
        const songs = (data.tracks || []).map(t => song(t));
        let html = '<h1>Results for “' + esc(q) + '”</h1>';
        if (q.trim().length >= 3) {
            html += '<div class="mx-btns"><button type="button" class="mx-btn sec" data-act="mix">Make a mix of “' + esc(q.trim()) + '”</button></div>';
        }
        if (!artists.length && !albums.length && !songs.length) html += '<div class="mx-note">No matches for “' + esc(q) + '”.</div>';
        if (artists.length) html += '<h2>Artists</h2>' + grid(artists.map(artistCard));
        if (albums.length) html += '<h2>Albums</h2>' + grid(albums.map(albumCard));
        if (songs.length) html += '<h2>Songs</h2>' + songList(songs, {});
        show(tk, html, { mix: () => makeMix(q.trim()) });
    }

    // ---- the page's frame -----------------------------------------------------
    const PLACES = [['#/', 'Home'], ['#/liked', 'Liked'], ['#/artists', 'Artists'], ['#/albums', 'Albums'],
                    ['#/playlists', 'Playlists'], ['#/podcasts', 'Podcasts'], ['#/mixes', 'Mixes'], ['#/history', 'History']];
    function route(stay) {
        const raw = (location.hash || '#/').replace(/^#\/?/, '');
        const parts = raw.split('/').map(p => { try { return decodeURIComponent(p); } catch (_) { return p; } });
        const at = parts[0] || '';
        root.querySelectorAll('.mx-nav a').forEach(a => {
            const mine = a.getAttribute('href').replace(/^#\/?/, '');
            const on = mine === at || (mine === 'artists' && at === 'artist') || (mine === 'albums' && at === 'album') ||
                (mine === 'playlists' && at === 'playlist') || (mine === 'mixes' && at === 'mix') ||
                (mine === 'podcasts' && at === 'podcast');
            a.classList.toggle('on', on);
            if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
        });
        if (stay !== true) window.scrollTo(0, 0);
        if (at === 'artists') return pageArtists();
        if (at === 'albums') {
            // "See all" from Newest releases: the albums, newest first.
            if (parts[1] === 'newest') {
                try { localStorage.setItem('krevon.music.albumSort', 'newest'); } catch (_) { /* this page only */ }
                history.replaceState(null, '', '#/albums');
            }
            return pageAlbums();
        }
        if (at === 'recent') return pageRecent();
        if (at === 'added') return pageAdded();
        if (at === 'artist' && parts[1]) return pageArtist(parts.slice(1).join('/'));
        if (at === 'album' && parts[1]) return pageAlbum(parts[1], parts.slice(2).join('/'));
        if (at === 'playlists') return pagePlaylists();
        if (at === 'playlist' && parts[1]) return pagePlaylist(parts[1]);
        if (at === 'mixes') return pageMixes();
        if (at === 'mix' && parts[1]) return pageMix(parts.slice(1).join('/'));
        if (at === 'history') return pageHistory();
        if (at === 'liked') return pageLiked(parts[1] || '');
        if (at === 'podcasts' && parts[1] === 'find') return pagePodcastFind(parts.slice(2).join('/'));
        if (at === 'podcasts') return pagePodcasts(parts[1] === 'shows');
        if (at === 'podcast' && parts[1]) return pagePodcast(parts[1]);
        if (at === 'search') return pageSearch(parts.slice(1).join('/'));
        return pageHome();
    }

    // The song playing is marked wherever it is listed.
    function markPlaying() {
        if (!view) return;
        const now = window.krevonMusic.current();
        const playing = window.krevonMusic.playing();
        view.querySelectorAll('.mx-song').forEach(r => {
            const mine = !!now && r.getAttribute('data-uuid') === now.uuid;
            r.classList.toggle('now', mine);
            r.classList.toggle('paused', mine && !playing);
        });
    }

    function onClick(ev) {
        const more = ev.target.closest('.mx-more');
        if (more) {
            ev.preventDefault();
            const row = more.closest('.mx-song'), box = more.closest('.mx-songs');
            songMenu(more, lists[Number(box.getAttribute('data-list'))], Number(row.getAttribute('data-i')));
            return;
        }
        const cardPlay = ev.target.closest('.mx-cardplay');
        if (cardPlay) {
            ev.preventDefault();
            playCard(cardPlay.getAttribute('data-play'), cardPlay.getAttribute('data-ref'), false);
            return;
        }
        const radio = ev.target.closest('a[data-radio]');
        if (radio) {
            ev.preventDefault();
            const p = radio.getAttribute('data-radio').split(SEP);
            startRadio(p[0], p[1]);
            return;
        }
        const doer = ev.target.closest('a[data-do]');
        if (doer) {
            ev.preventDefault();
            if (doer.getAttribute('data-do') === 'new-playlist') newPlaylist();
            return;
        }
        const letter = ev.target.closest('[data-letter]');
        if (letter) {
            const to = document.getElementById('mx-l-' + letter.getAttribute('data-letter'));
            if (to) to.scrollIntoView({ behavior: 'smooth', block: 'start' });
            return;
        }
        const act = ev.target.closest('[data-act]');
        if (act) {
            const fn = acts[act.getAttribute('data-act')];
            if (fn) { ev.preventDefault(); fn(); }
            return;
        }
        const row = ev.target.closest('.mx-song');
        if (row && !ev.target.closest('a, button')) {
            const list = lists[Number(row.closest('.mx-songs').getAttribute('data-list'))];
            const i = Number(row.getAttribute('data-i'));
            const now = window.krevonMusic.current();
            // The song playing: its row pauses and plays it.
            if (now && list.songs[i] && now.uuid === list.songs[i].uuid) { window.krevonMusic.toggle(); return; }
            play(list.songs, i, list.o.quiet ? { quiet: true } : { recent: list.o.recent });
        }
    }

    function mount(into) {
        root = into;
        root.classList.add('mx');
        root.innerHTML =
            '<div class="mx-top"><nav class="mx-nav" aria-label="Music">' +
            PLACES.map(p => '<a href="' + p[0] + '">' + p[1] + '</a>').join('') + '</nav>' +
            '<form class="mx-search" role="search"><input type="search" placeholder="Search music" aria-label="Search music" autocomplete="off"></form></div>' +
            '<div class="mx-view" id="mx-view"></div>';
        view = root.querySelector('#mx-view');
        root.addEventListener('click', onClick);
        root.addEventListener('keydown', ev => {
            if (ev.key === 'Enter' && ev.target.classList && ev.target.classList.contains('mx-song')) ev.target.click();
        });
        document.addEventListener('mousedown', ev => { if (menuEl && !menuEl.contains(ev.target)) closeMenu(); });
        window.addEventListener('scroll', closeMenu, true);
        const form = root.querySelector('.mx-search'), field = form.querySelector('input');
        let typing = null;
        const go = () => {
            const to = field.value.trim() ? '#/search/' + enc(field.value.trim()) : '#/';
            // More letters of the same search: one step of Back, not one a word.
            if (/^#\/search/.test(location.hash) && to.indexOf('#/search') === 0) {
                history.replaceState(null, '', to);
                route();
            } else {
                location.hash = to;
            }
        };
        form.addEventListener('submit', ev => { ev.preventDefault(); clearTimeout(typing); go(); });
        // The matches follow the words, a moment after the last key.
        field.addEventListener('input', () => { clearTimeout(typing); typing = setTimeout(go, 350); });
        window.addEventListener('hashchange', route);
        let resized = null;
        window.addEventListener('resize', () => { clearTimeout(resized); resized = setTimeout(trimRails, 120); });
        window.addEventListener('krevon-music', markPlaying);
        // Something liked or not from the player's bar while Liked is open:
        // the page follows (a moment later: one press, one redraw).
        let relike = null;
        window.addEventListener('krevon-music-liked', () => {
            if (!/^#\/liked/.test(location.hash) || !view.querySelector('.mx-liked')) return;
            clearTimeout(relike);
            relike = setTimeout(() => { if (/^#\/liked/.test(location.hash)) route(true); }, 400);
        });
        // What is liked first (one small answer), so a page's Like button
        // and a song's menu know from the first page drawn.
        L().load().then(() => route(), () => route());
    }

    window.krevonMusicApp = { mount: mount };
})();
