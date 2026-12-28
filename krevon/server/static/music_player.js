// Music in a browser: the player (2026-12-13; as the apps have it,
// 2026-12-16).
//
// A bar along the foot of Watch's Music that plays a queue of songs, and
// opens into Now playing: the cover, what is coming up, and the song's
// lyrics. It does what the TV's and the phone's players do: shuffle,
// repeat (all, one), Keep playing (more like it from Krevon radio when
// the queue ends), Play next and Add to queue, each song at its own
// level, what was played put in Recently played, and a song heard for 30
// seconds, or half of it, said once to the server (library/music/played).
//
// It is Watch's: on Admin nothing plays, so there the bar is never made
// and play() does nothing. A song is the library's own file, sent by the
// same request that plays a movie file (library/entries/<uuid>/stream),
// to a signed-in person only. The queue and the place in it are kept for
// the tab, so a page opened again picks the music up where it was.
(function () {
    'use strict';

    const KEEP = 'krevon-music';
    // Songs are leveled to one loudness by a number of dB each (gain); an
    // <audio> can only be turned down, so the bar starts below full and
    // a song that needs lifting has room.
    const HEADROOM = 0.7;
    const REPEAT_NEXT = { off: 'all', all: 'one', one: 'off' };

    let audio = null, bar = null, panel = null;
    let queue = [], at = -1;
    let straight = null;       // the queue as it was before Shuffle (null: not shuffled)
    let repeat = 'off';
    let said = false;          // this song's play has been told to the server
    let lastSaved = 0;
    let radioAsked = 0;
    let lyrics = { path: null, data: null, lit: -1 };
    let tab = 'queue';         // Now playing's side: 'queue' or 'lyrics'

    function onWatch() {
        try { return window.krevonCommon.pageSide() === 'watch'; } catch (_) { return false; }
    }
    function stored(key, otherwise) {
        try { const v = localStorage.getItem(key); return v === null ? otherwise : v; } catch (_) { return otherwise; }
    }
    function store(key, value) {
        try { localStorage.setItem(key, value); } catch (_) { /* private mode: for this page only */ }
    }
    let volume = Math.max(0, Math.min(1, parseFloat(stored('krevon.music.volume', '1')) || 0));
    function keepPlayingOn() { return stored('krevon.keepPlaying', 'on') !== 'off'; }

    function fmt(s) {
        if (!isFinite(s) || s < 0) return '0:00';
        s = Math.floor(s);
        const m = Math.floor(s / 60), r = s % 60;
        return m + ':' + (r < 10 ? '0' : '') + r;
    }
    function esc(x) {
        return String(x == null ? '' : x).replace(/[&<>"']/g,
            c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    }
    // A cover no larger than it is drawn (the server's ?size=).
    function sized(url, px) {
        const u = String(url || '');
        if (u.indexOf('/runtime/music_art/') !== 0 || u.indexOf('?') >= 0) return u;
        return u + '?size=' + px;
    }

    // The TV app's signs, so the three players read as one.
    const ICONS = {
        play: ['M8 5v14l11-7z'],
        pause: ['M6 5h3.5v14H6z', 'M14.5 5H18v14h-3.5z'],
        prev: ['M6 6h2.4v12H6z', 'M20 6v12l-9.5-6z'],
        next: ['M15.6 6H18v12h-2.4z', 'M4 6v12l9.5-6z'],
        queue: ['M4 5h12v2H4z', 'M4 10h12v2H4z', 'M4 15h7v2H4z', 'M15 13l6 3.5-6 3.5z'],
        close: ['M6.4 5L12 10.6 17.6 5 19 6.4 13.4 12 19 17.6 17.6 19 12 13.4 6.4 19 5 17.6 10.6 12 5 6.4z'],
        down: ['M5.4 8.6L12 15.2l6.6-6.6L20 10l-8 8-8-8z'],
        volume: ['M4 9v6h4l5 4V5L8 9H4z', 'M15.5 8.5a5 5 0 010 7l-1.2-1.2a3.3 3.3 0 000-4.6z'],
    };
    const STROKES = {
        shuffle: ['M3 7h4c1.5 0 2.4.8 3.3 2.1l3.4 5.8c.9 1.3 1.8 2.1 3.3 2.1H21',
                  'M3 17h4c1.5 0 2.4-.8 3.3-2.1l3.4-5.8C14.6 7.8 15.5 7 17 7H21',
                  'M18 4l3 3-3 3', 'M18 14l3 3-3 3'],
        repeat: ['M7 7h10a4 4 0 014 4v1', 'M17 3l4 4-4 4', 'M17 17H7a4 4 0 01-4-4v-1', 'M7 21l-4-4 4-4'],
        repeat1: ['M7 7h10a4 4 0 014 4v1', 'M17 3l4 4-4 4', 'M17 17H7a4 4 0 01-4-4v-1', 'M7 21l-4-4 4-4',
                  'M11 10.5l1.6-1V15'],
        // Liked: a plus to like the song, a tick while it is liked.
        plus: ['M12 5v14', 'M5 12h14'],
        check: ['M5 12.5l4.5 4.5L19 7.5'],
        // The lying eight: the music keeps playing after the queue.
        keep: ['M7 8.5C5 8.5 3.5 10.1 3.5 12s1.5 3.5 3.5 3.5c3.5 0 6.5-7 10-7'
               + ' 2 0 3.5 1.6 3.5 3.5s-1.5 3.5-3.5 3.5c-3.5 0-6.5-7-10-7z'],
    };
    function icon(name) {
        const stroke = STROKES[name];
        const paths = (stroke || ICONS[name] || []).map(d => stroke
            ? '<path d="' + d + '" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
            : '<path d="' + d + '" fill="currentColor"/>').join('');
        return '<svg viewBox="0 0 24 24" class="kmp-ico" aria-hidden="true">' + paths + '</svg>';
    }

    function style() {
        if (document.getElementById('kmp-style')) return;
        const s = document.createElement('style');
        s.id = 'kmp-style';
        s.textContent = [
            '.kmp{position:fixed;left:var(--kmp-left,0px);right:0;bottom:0;z-index:800;display:flex;align-items:center;gap:0.8em;',
            'padding:0.5em 1.1em;background:var(--p-surface,#141a26);border-top:1px solid var(--p-border,#2a3142);}',
            '.kmp[hidden],.kmpx[hidden]{display:none}',
            '.kmp-ico{width:1.25em;height:1.25em;display:block}',
            '.kmp-art{width:3em;height:3em;border-radius:6px;object-fit:cover;flex:none;background:linear-gradient(135deg,#2b3d5c,#1b2740);cursor:pointer}',
            '.kmp-what{min-width:0;flex:0 1 15em;cursor:pointer}',
            '.kmp-title,.kmp-sub{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
            '.kmp-title{font-weight:600}.kmp-sub{font-size:0.85em;opacity:0.7}',
            '.kmp button,.kmpx button.kmp-b{background:none;border:none;color:inherit;cursor:pointer;padding:0.35em;border-radius:6px;flex:none;line-height:0}',
            '.kmp button:hover,.kmpx button.kmp-b:hover{background:var(--p-accent-soft,rgba(91,141,239,0.15))}',
            '.kmp button:disabled{opacity:0.35;cursor:default}',
            '.kmp button.on,.kmpx button.kmp-b.on{color:var(--p-accent,#5b8def)}',
            '.kmp-skip{font:700 12px/1.6 Inter,system-ui,sans-serif;letter-spacing:0.02em;padding:0 0.15em;display:inline-block}',
            '.kmp .kmp-play .kmp-ico,.kmpx .kmp-play .kmp-ico{width:1.9em;height:1.9em}',
            // A slider as the browser draws one (the portal boxes every input).
            '.kmp-seek,.kmp-vol{-webkit-appearance:auto!important;appearance:auto!important;background:transparent!important;border:none!important;padding:0!important;margin:0;height:1.4em;box-shadow:none!important;accent-color:var(--p-accent,#5b8def)}',
            '.kmp-seek{flex:1 1 8em;min-width:5em}',
            '.kmp-vol{width:5.5em;flex:none}',
            '.kmp-time{font-size:0.85em;opacity:0.75;font-variant-numeric:tabular-nums;flex:none}',
            'body.kmp-on .p-content{padding-bottom:5.8em}',
            '@media (max-width:900px){.kmp .kmp-vol,.kmp .kmp-shuffle,.kmp .kmp-repeat,.kmp .kmp-len{display:none}}',
            '@media (max-width:700px){.kmp{gap:0.4em;padding:0.5em 0.6em}.kmp-what{flex:1 1 6em}.kmp .kmp-seek,.kmp .kmp-now{display:none}}',
            // Now playing
            '.kmpx{position:fixed;left:var(--kmp-left,0px);right:0;top:0;bottom:0;z-index:790;background:var(--p-bg,#0d1220);',
            'display:grid;grid-template-columns:minmax(16em,26em) minmax(0,1fr);gap:2.5em;padding:2.2em 2.5em 6.5em;overflow:hidden}',
            '.kmpx-shut{position:absolute;top:0.9em;right:1.1em}',
            '.kmpx-now{display:flex;flex-direction:column;justify-content:center;gap:0.9em;min-width:0;min-height:0}',
            '.kmpx-cover{width:100%;aspect-ratio:1/1;max-height:46vh;object-fit:cover;border-radius:12px;background:linear-gradient(135deg,#2b3d5c,#1b2740);align-self:center;max-width:46vh}',
            '.kmpx-title{font-size:1.5em;font-weight:700;line-height:1.2}',
            '.kmpx-what{flex:1;min-width:0}.kmpx .kmp-like .kmp-ico{width:1.6em;height:1.6em}',
            '.kmp-like[hidden]{display:none}',
            '.kmpx-sub a{color:inherit;opacity:0.8;text-decoration:none}.kmpx-sub a:hover{color:var(--p-accent,#5b8def);opacity:1}',
            '.kmpx-line{display:flex;align-items:center;gap:0.6em}',
            '.kmpx-ctl{display:flex;align-items:center;justify-content:center;gap:0.9em}',
            '.kmpx-side{display:flex;flex-direction:column;min-width:0;min-height:0}',
            '.kmpx-tabs{display:flex;gap:0.4em;margin-bottom:0.8em}',
            '.kmpx-tab{background:none;border:1px solid var(--p-border,#2a3142);color:inherit;border-radius:999px;padding:0.35em 1em;cursor:pointer;font:inherit}',
            '.kmpx-tab.on{background:var(--p-accent,#5b8def);border-color:var(--p-accent,#5b8def);color:#fff}',
            '.kmpx-body{flex:1;overflow-y:auto;min-height:0;position:relative}',
            '.kmpx-q{display:flex;align-items:center;gap:0.8em;padding:0.4em 0.5em;border-radius:8px;cursor:pointer}',
            '.kmpx-q:hover{background:var(--p-surface,#141a26)}',
            '.kmpx-q.now{background:var(--p-accent-soft,rgba(91,141,239,0.15))}',
            '.kmpx-q.past{opacity:0.5}',
            '.kmpx-q img,.kmpx-q .kmpx-noart{width:2.6em;height:2.6em;border-radius:5px;object-fit:cover;flex:none;background:var(--p-surface-2,#222)}',
            '.kmpx-q .w{min-width:0;flex:1}.kmpx-q .t,.kmpx-q .s{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
            '.kmpx-q .s{font-size:0.85em;opacity:0.7}.kmpx-q .d{font-size:0.85em;opacity:0.7;font-variant-numeric:tabular-nums}',
            '.kmpx-q .x{visibility:hidden}.kmpx-q:hover .x{visibility:visible}',
            '.kmpx-ly{font-size:1.25em;line-height:1.5;padding:0.25em 0.2em;opacity:0.45;transition:opacity 0.2s}',
            '.kmpx-ly.on{opacity:1;font-weight:700;color:var(--p-accent,#5b8def)}.kmpx-ly.past{opacity:0.3}',
            '.kmpx-ly.gap{height:1em}.kmpx-plain .kmpx-ly{opacity:0.9;font-size:1.05em}',
            '.kmpx-note{opacity:0.65;padding:1em 0.5em}',
            '@media (max-width:900px){.kmpx{grid-template-columns:1fr;grid-template-rows:auto minmax(0,1fr);gap:1em;padding:1.2em 1em 6em}',
            '.kmpx-cover{max-height:22vh;max-width:22vh}}',
        ].join('');
        document.head.appendChild(s);
    }

    function build() {
        if (bar || !onWatch()) return !!bar;
        style();
        bar = document.createElement('div');
        bar.className = 'kmp';
        bar.id = 'kmp';
        bar.hidden = true;
        bar.setAttribute('role', 'region');
        bar.setAttribute('aria-label', 'Music player');
        const b = (cls, label, ico) => '<button type="button" class="' + cls + '" title="' + label +
            '" aria-label="' + label + '">' + icon(ico) + '</button>';
        bar.innerHTML =
            '<img class="kmp-art" alt="" title="Now playing">' +
            '<div class="kmp-what" title="Now playing"><div class="kmp-title"></div><div class="kmp-sub"></div></div>' +
            b('kmp-shuffle', 'Shuffle', 'shuffle') + b('kmp-prev', 'Previous', 'prev') +
            b('kmp-play', 'Play', 'play') + b('kmp-next', 'Next', 'next') + b('kmp-repeat', 'Repeat', 'repeat') +
            b('kmp-like', 'Add to Liked', 'plus') +
            '<span class="kmp-time kmp-now">0:00</span>' +
            '<input type="range" class="kmp-seek" min="0" max="1000" value="0" aria-label="Position">' +
            '<span class="kmp-time kmp-len">0:00</span>' +
            '<input type="range" class="kmp-vol" min="0" max="100" value="100" aria-label="Volume" title="Volume">' +
            b('kmp-open', 'Coming up and lyrics', 'queue') + b('kmp-close', 'Stop and close', 'close');
        document.body.appendChild(bar);

        panel = document.createElement('div');
        panel.className = 'kmpx';
        panel.id = 'kmpx';
        panel.hidden = true;
        panel.setAttribute('role', 'dialog');
        panel.setAttribute('aria-label', 'Now playing');
        panel.innerHTML =
            '<button type="button" class="kmp-b kmpx-shut" title="Close" aria-label="Close">' + icon('down') + '</button>' +
            '<div class="kmpx-now">' +
            '<img class="kmpx-cover" alt="">' +
            '<div class="kmpx-line"><div class="kmpx-what"><div class="kmpx-title"></div><div class="kmpx-sub"></div></div>' +
            '<button type="button" class="kmp-b kmp-like" title="Add to Liked" aria-label="Add to Liked">' + icon('plus') + '</button></div>' +
            '<div class="kmpx-line"><span class="kmp-time kmp-now">0:00</span>' +
            '<input type="range" class="kmp-seek" min="0" max="1000" value="0" aria-label="Position">' +
            '<span class="kmp-time kmp-len">0:00</span></div>' +
            '<div class="kmpx-ctl">' +
            '<button type="button" class="kmp-b kmp-shuffle" title="Shuffle" aria-label="Shuffle">' + icon('shuffle') + '</button>' +
            '<button type="button" class="kmp-b kmp-prev" title="Previous" aria-label="Previous">' + icon('prev') + '</button>' +
            '<button type="button" class="kmp-b kmp-play" title="Play" aria-label="Play">' + icon('play') + '</button>' +
            '<button type="button" class="kmp-b kmp-next" title="Next" aria-label="Next">' + icon('next') + '</button>' +
            '<button type="button" class="kmp-b kmp-repeat" title="Repeat" aria-label="Repeat">' + icon('repeat') + '</button>' +
            '<button type="button" class="kmp-b kmp-keep" title="Keep playing" aria-label="Keep playing">' + icon('keep') + '</button>' +
            '</div>' +
            '<div class="kmpx-line">' + icon('volume') +
            '<input type="range" class="kmp-vol" min="0" max="100" value="100" aria-label="Volume" style="flex:1"></div>' +
            '</div>' +
            '<div class="kmpx-side"><div class="kmpx-tabs">' +
            '<button type="button" class="kmpx-tab" data-tab="queue">Coming up</button>' +
            '<button type="button" class="kmpx-tab" data-tab="lyrics">Lyrics</button></div>' +
            '<div class="kmpx-body"></div></div>';
        document.body.appendChild(panel);

        audio = new Audio();
        audio.preload = 'metadata';

        const both = sel => [].concat(Array.from(bar.querySelectorAll(sel)), Array.from(panel.querySelectorAll(sel)));
        both('.kmp-prev').forEach(e => e.addEventListener('click', prev));
        both('.kmp-next').forEach(e => e.addEventListener('click', () => next(true)));
        both('.kmp-play').forEach(e => e.addEventListener('click', toggle));
        both('.kmp-shuffle').forEach(e => e.addEventListener('click', () => {
            if ((song() || {}).podcast) nudge(-15); else setShuffle(!straight);
        }));
        both('.kmp-repeat').forEach(e => e.addEventListener('click', () => {
            if ((song() || {}).podcast) nudge(30); else setRepeat(REPEAT_NEXT[repeat] || 'off');
        }));
        both('.kmp-like').forEach(e => e.addEventListener('click', () => {
            const t = song();
            if (t && t.id != null) liked.set('song', { entry_id: t.id }, !liked.has('song', { entry_id: t.id }));
        }));
        window.addEventListener('krevon-music-liked', paintLike);
        liked.load();
        both('.kmp-seek').forEach(seek => seek.addEventListener('input', () => {
            if (isFinite(audio.duration) && audio.duration > 0) {
                audio.currentTime = (seek.value / 1000) * audio.duration;
            }
        }));
        both('.kmp-vol').forEach(v => v.addEventListener('input', () => setVolume(v.value / 100)));
        panel.querySelector('.kmp-keep').addEventListener('click', () => {
            store('krevon.keepPlaying', keepPlayingOn() ? 'off' : 'on');
            paint();
        });
        bar.querySelector('.kmp-close').addEventListener('click', stop);
        bar.querySelector('.kmp-open').addEventListener('click', () => open(panel.hidden));
        bar.querySelector('.kmp-art').addEventListener('click', () => open(panel.hidden));
        bar.querySelector('.kmp-what').addEventListener('click', () => open(panel.hidden));
        panel.querySelector('.kmpx-shut').addEventListener('click', () => open(false));
        panel.querySelectorAll('.kmpx-tab').forEach(t => t.addEventListener('click', () => {
            tab = t.getAttribute('data-tab');
            paintSide();
        }));
        // A link in Now playing (the artist, the album) leads into the
        // library: the panel gets out of its way.
        panel.addEventListener('click', ev => { if (ev.target.closest('a[href]')) open(false); });
        panel.querySelector('.kmpx-body').addEventListener('click', onQueueClick);
        // No cover, or one that won't load: its place stays, in a quiet colour.
        both('.kmp-art, .kmpx-cover').forEach(i => i.addEventListener('error', function () { this.removeAttribute('src'); }));
        document.addEventListener('keydown', ev => {
            if (ev.key === 'Escape' && panel && !panel.hidden) open(false);
        });

        audio.addEventListener('timeupdate', onTime);
        audio.addEventListener('ended', () => { tellPlace(true); next(false); });
        audio.addEventListener('play', paint);
        audio.addEventListener('pause', () => { paint(); tellPlace(true); keep(true); });
        audio.addEventListener('loadedmetadata', onTime);
        audio.addEventListener('error', () => {
            // A song that won't play (a kind of file this browser can't,
            // or one that has gone): on to the next, once round at most.
            if (queue.length > 1 && at < queue.length - 1) next(false);
            else paint();
        });
        window.addEventListener('pagehide', () => keep(true));
        setInterval(tickLyrics, 250);
        place();
        window.addEventListener('resize', place);
        const main = document.querySelector('.p-main');
        if (main && 'ResizeObserver' in window) new ResizeObserver(place).observe(main);
        return true;
    }

    // The bar and Now playing lie over the page's own part, beside the
    // menu however wide it is (open, folded to its signs, or a drawer on
    // a phone).
    function place() {
        const main = document.querySelector('.p-main');
        const left = main ? Math.max(0, Math.round(main.getBoundingClientRect().left)) : 0;
        document.documentElement.style.setProperty('--kmp-left', left + 'px');
    }

    function song() { return (at >= 0 && at < queue.length) ? queue[at] : null; }
    function all(sel) {
        return [].concat(Array.from(bar.querySelectorAll(sel)), Array.from(panel.querySelectorAll(sel)));
    }
    // Pages that show songs mark the one playing.
    function tell() {
        try { window.dispatchEvent(new CustomEvent('krevon-music')); } catch (_) { /* an old browser */ }
    }

    function open(show) {
        if (!panel) return;
        panel.hidden = !show || !song();
        if (!panel.hidden) paintSide();
    }

    function paint() {
        if (!bar) return;
        const t = song();
        bar.hidden = !t;
        document.body.classList.toggle('kmp-on', !!t);
        if (!t) { panel.hidden = true; tell(); return; }
        const sub = [t.artist, t.album].filter(Boolean).join(' · ');
        const episode = !!t.podcast;
        bar.querySelector('.kmp-title').textContent = t.title || '';
        bar.querySelector('.kmp-sub').textContent = sub;
        panel.querySelector('.kmpx-title').textContent = t.title || '';
        // On the Music page these lead to the artist and the album.
        const here = location.pathname === '/static/music.html';
        const link = (text, hash) => here ? '<a href="' + hash + '">' + esc(text) + '</a>' : esc(text);
        panel.querySelector('.kmpx-sub').innerHTML = episode
            ? (t.show ? link(t.artist || 'Podcast', '#/podcast/' + encodeURIComponent(t.show)) : esc(t.artist || '')) : [
            t.artist ? link(t.artist, '#/artist/' + encodeURIComponent(t.artist)) : '',
            t.artist && t.album ? link(t.album, '#/album/' + encodeURIComponent(t.artist) + '/' + encodeURIComponent(t.album)) : esc(t.album || ''),
        ].filter(Boolean).join(' · ');
        [[bar.querySelector('.kmp-art'), 160], [panel.querySelector('.kmpx-cover'), 800]].forEach(([art, px]) => {
            const src = t.cover ? sized(t.cover, px) : '';
            if (!src) art.removeAttribute('src');
            else if (art.getAttribute('src') !== src) art.src = src;
        });
        const playing = audio && !audio.paused;
        all('.kmp-play').forEach(btn => {
            btn.innerHTML = icon(playing ? 'pause' : 'play');
            btn.title = playing ? 'Pause' : 'Play';
            btn.setAttribute('aria-label', btn.title);
        });
        all('.kmp-next').forEach(btn => {
            btn.disabled = at >= queue.length - 1 && repeat !== 'all' && (!keepPlayingOn() || episode);
        });
        all('.kmp-shuffle').forEach(btn => {
            // An episode: 15 seconds back, where a song has Shuffle.
            btn.innerHTML = episode ? '<span class="kmp-skip">−15</span>' : icon('shuffle');
            btn.classList.toggle('on', !episode && !!straight);
            btn.title = episode ? 'Back 15 seconds' : 'Shuffle';
            btn.setAttribute('aria-label', btn.title);
            if (episode) btn.removeAttribute('aria-pressed'); else btn.setAttribute('aria-pressed', straight ? 'true' : 'false');
        });
        all('.kmp-repeat').forEach(btn => {
            // An episode: 30 seconds on, where a song has Repeat.
            btn.innerHTML = episode ? '<span class="kmp-skip">+30</span>' : icon(repeat === 'one' ? 'repeat1' : 'repeat');
            btn.classList.toggle('on', !episode && repeat !== 'off');
            btn.title = episode ? 'On 30 seconds'
                : repeat === 'one' ? 'Repeat: this song' : repeat === 'all' ? 'Repeat: the queue' : 'Repeat';
            btn.setAttribute('aria-label', btn.title);
        });
        paintLike();
        const keepBtn = panel.querySelector('.kmp-keep');
        keepBtn.classList.toggle('on', keepPlayingOn());
        keepBtn.title = keepPlayingOn() ? 'Keep playing is on: more like this when the queue ends'
            : 'Keep playing is off: the music stops when the queue ends';
        keepBtn.setAttribute('aria-label', keepBtn.title);
        all('.kmp-vol').forEach(v => { v.value = Math.round(volume * 100); });
        if (!panel.hidden) paintSide();
        mediaSession(t, playing);
        tell();
    }

    // Now playing's side: what is coming up, or the song's lyrics.
    function paintSide() {
        if (!panel) return;
        const has = !!(lyrics.data && lyrics.path === (song() || {}).path);
        const lyTab = panel.querySelector('.kmpx-tab[data-tab="lyrics"]');
        lyTab.hidden = !has;
        if (tab === 'lyrics' && !has) tab = 'queue';
        panel.querySelectorAll('.kmpx-tab').forEach(t => t.classList.toggle('on', t.getAttribute('data-tab') === tab));
        const body = panel.querySelector('.kmpx-body');
        body.classList.toggle('kmpx-plain', tab === 'lyrics' && has && !lyrics.data.synced);
        if (tab === 'lyrics') {
            body.innerHTML = lyrics.data.lines.map(l =>
                '<div class="kmpx-ly' + (l.text ? '' : ' gap') + '">' + esc(l.text || '') + '</div>').join('');
            lyrics.lit = -1;
            tickLyrics(true);
            return;
        }
        body.innerHTML = queue.map((t, i) =>
            '<div class="kmpx-q' + (i === at ? ' now' : i < at ? ' past' : '') + '" data-i="' + i + '">' +
            (t.cover ? '<img alt="" loading="lazy" src="' + esc(sized(t.cover, 160)) + '">' : '<span class="kmpx-noart"></span>') +
            '<div class="w"><div class="t">' + esc(t.title || '') + '</div><div class="s">' +
            esc([t.artist, t.album].filter(Boolean).join(' · ')) + '</div></div>' +
            '<span class="d">' + (t.duration ? fmt(t.duration) : '') + '</span>' +
            (i === at ? '' : '<button type="button" class="kmp-b x" title="Take out of the queue" aria-label="Take out of the queue">' +
                icon('close') + '</button>') +
            '</div>').join('') +
            (keepPlayingOn() && repeat === 'off'
                ? '<div class="kmpx-note">Then more like this, from Krevon radio.</div>' : '');
        const now = body.querySelector('.kmpx-q.now');
        if (now) body.scrollTop = Math.max(0, now.offsetTop - 60);
    }

    function onQueueClick(ev) {
        const row = ev.target.closest('.kmpx-q');
        if (!row) return;
        const i = Number(row.getAttribute('data-i'));
        if (ev.target.closest('.x')) remove(i); else jump(i);
    }

    function onTime() {
        if (!bar || !audio) return;
        const len = isFinite(audio.duration) && audio.duration > 0
            ? audio.duration : ((song() || {}).duration || 0);
        all('.kmp-now').forEach(e => { e.textContent = fmt(audio.currentTime); });
        all('.kmp-len').forEach(e => { e.textContent = fmt(len); });
        if (len > 0) all('.kmp-seek').forEach(e => { e.value = Math.round((audio.currentTime / len) * 1000); });
        // Heard: 30 seconds of it, or half. Said once.
        const t = song();
        if (t && !said && len > 0 && audio.currentTime >= Math.min(30, len / 2)) {
            said = true;
            tellPlayed(t);
        }
        tellPlace(false);
        keep(false);
    }

    // ---- a podcast's episode ---------------------------------------------
    // Where the person is in it, told to the server every 15 seconds of it,
    // when it is paused and when it ends: every screen of theirs picks it
    // up there, and near its end the server counts it finished.
    let placeSaid = null;          // {episode, at}
    function tellPlace(force) {
        const t = song();
        if (!t || !t.podcast || !audio) return;
        const now = audio.currentTime || 0;
        if (!(now > 0)) return;
        if (!force && placeSaid && placeSaid.episode === t.podcast && Math.abs(now - placeSaid.at) < 15) return;
        placeSaid = { episode: t.podcast, at: now };
        try {
            fetch('/library/music/podcasts/place', {
                method: 'POST', headers: { 'content-type': 'application/json' }, keepalive: true,
                body: JSON.stringify({ episode_id: t.podcast, position: now }),
            }).then(() => {
                if (force) document.dispatchEvent(new CustomEvent('krevon-podcast-place'));
            }).catch(() => {});
        } catch (_) { /* a place not kept is not worth stopping for */ }
    }
    // 15 seconds back or 30 on (an episode's keys where a song has Shuffle
    // and Repeat).
    function nudge(seconds) {
        if (!song() || !audio) return;
        const len = isFinite(audio.duration) ? audio.duration : 0;
        try { audio.currentTime = Math.max(0, Math.min(len > 1 ? len - 1 : Infinity, (audio.currentTime || 0) + seconds)); } catch (_) {}
    }

    function tellPlayed(t) {
        if (!t.id) return;
        try {
            fetch('/library/music/played', {
                method: 'POST', headers: { 'content-type': 'application/json' },
                body: JSON.stringify({ entry_id: t.id }),
            }).catch(() => {});
        } catch (_) { /* a play that isn't counted is not worth stopping the music for */ }
    }

    // What was played goes in Recently played: what the page says it was
    // (an artist, a playlist, a mix), else the album of the song that starts.
    function recordRecent(recent, first) {
        let r = recent;
        if (!r && first && first.artist && first.album) {
            r = { kind: 'album', ref: first.artist + '\u001f' + first.album, title: first.album, art: first.cover };
        }
        if (!r || !r.ref || !r.title) return;
        try {
            fetch('/library/music/recent', {
                method: 'POST', headers: { 'content-type': 'application/json' },
                body: JSON.stringify({ kind: r.kind, ref: String(r.ref), title: r.title, art: r.art || null }),
            }).catch(() => {});
        } catch (_) { /* as above */ }
    }

    function applyVolume() {
        if (!audio) return;
        const t = song();
        const gain = (t && typeof t.gain === 'number' && isFinite(t.gain)) ? t.gain : 0;
        audio.volume = Math.max(0, Math.min(1, volume * HEADROOM * Math.pow(10, gain / 20)));
    }
    function setVolume(v) {
        volume = Math.max(0, Math.min(1, v));
        store('krevon.music.volume', String(volume));
        applyVolume();
        all('.kmp-vol').forEach(e => { e.value = Math.round(volume * 100); });
    }

    function load(index, seconds) {
        at = index;
        said = false;
        const t = song();
        if (!t) { paint(); return; }
        // An episode's audio is handed on by the server (the pages load
        // nothing from other sites); it starts where the person left it.
        audio.src = t.podcast ? '/library/music/podcasts/episodes/' + encodeURIComponent(t.podcast) + '/audio'
            : '/library/entries/' + encodeURIComponent(t.uuid) + '/stream';
        placeSaid = null;
        if (t.podcast && !(seconds > 0) && t.start > 5) seconds = t.start;
        if (t.podcast) t.start = 0;
        applyVolume();
        if (seconds > 0) {
            const jumpTo = () => {
                try { audio.currentTime = seconds; } catch (_) {}
                // Resumed past the point a play counts: it was already said.
                if (seconds >= 30) said = true;
            };
            if (audio.readyState >= 1) jumpTo();
            else audio.addEventListener('loadedmetadata', jumpTo, { once: true });
        }
        loadLyrics(t);
        paint();
    }

    // `carried`: the music came with the person from the page before. A
    // browser that wants a press before it plays sound gets the first one
    // made anywhere on this page (a click, a key): the music goes on then,
    // without the bar's Play having to be found.
    function start(carried) {
        const p = audio.play();
        if (p && p.catch) p.catch(() => {
            paint();                                  // the browser wants a press first: the bar shows Play
            if (carried === true) whenPressed();
        });
    }
    function whenPressed() {
        const go = () => {
            document.removeEventListener('pointerdown', go, true);
            document.removeEventListener('keydown', go, true);
            if (song() && audio && audio.paused && !heldForVideo) start();
        };
        document.addEventListener('pointerdown', go, true);
        document.addEventListener('keydown', go, true);
    }
    // A video on this page (a movie, an episode) takes the sound: the
    // music waits, and goes on when the video is closed if it was playing.
    let heldForVideo = false;
    function holdForVideo() {
        if (!audio || !song()) return;
        if (!audio.paused) { heldForVideo = true; audio.pause(); }
    }
    function afterVideo() {
        if (!heldForVideo) return;
        heldForVideo = false;
        if (audio && song() && audio.paused) start();
    }

    // A song of the library (uuid) or a podcast's episode (podcast: its number).
    function usable(tracks) { return (tracks || []).filter(t => t && (t.uuid || t.podcast)); }

    // `opts.recent`: what this is, for Recently played ({kind, ref, title,
    // art}); `opts.shuffle`: start it shuffled; `opts.quiet`: leave
    // Recently played alone (more of what was already playing).
    function play(tracks, index, opts) {
        if (!onWatch()) return false;                 // nothing plays on Admin
        const list = usable(tracks);
        if (!list.length || !build()) return false;
        opts = opts || {};
        let first = Math.max(0, Math.min(list.length - 1, index || 0));
        straight = null;
        queue = list.slice();
        if (opts.shuffle) {
            straight = list.slice();
            queue = shuffled(list);
            first = 0;
        }
        load(first, 0);
        start();
        if (!opts.quiet) recordRecent(opts.recent, queue[first]);
        keep(true);
        return true;
    }

    function shuffled(list) {
        const b = list.slice();
        for (let i = b.length - 1; i > 0; i--) {
            const j = Math.floor(Math.random() * (i + 1));
            const t = b[i]; b[i] = b[j]; b[j] = t;
        }
        return b;
    }

    // Shuffle on: what is still to come is put in another order (the song
    // playing stays). Off: the queue as it was, from this song on.
    function setShuffle(on) {
        const now = song();
        if (!now) return;
        if (on && !straight) {
            straight = queue.slice();
            queue = queue.slice(0, at + 1).concat(shuffled(queue.slice(at + 1)));
        } else if (!on && straight) {
            const place = straight.indexOf(now);
            queue = straight;
            straight = null;
            at = place >= 0 ? place : 0;
        }
        paint();
        keep(true);
    }

    function setRepeat(mode) {
        repeat = REPEAT_NEXT.hasOwnProperty(mode) ? mode : 'off';
        paint();
        keep(true);
    }

    // After the song playing; at the end of the queue.
    function playNext(tracks) { return insert(tracks, at + 1); }
    function addToQueue(tracks) { return insert(tracks, queue.length); }
    function insert(tracks, where) {
        const list = usable(tracks);
        if (!list.length) return 0;
        if (!song()) return play(list, 0) ? list.length : 0;
        queue.splice.apply(queue, [where, 0].concat(list));
        if (straight) straight = straight.concat(list);
        paint();
        keep(true);
        return list.length;
    }

    function jump(i) {
        if (i < 0 || i >= queue.length) return;
        load(i, 0);
        start();
        keep(true);
    }

    function remove(i) {
        if (i < 0 || i >= queue.length || i === at) return;
        const gone = queue.splice(i, 1)[0];
        if (straight) { const k = straight.indexOf(gone); if (k >= 0) straight.splice(k, 1); }
        if (i < at) at -= 1;
        paint();
        keep(true);
    }

    function toggle() {
        if (!audio || !song()) return;
        if (audio.paused) start(); else audio.pause();
    }

    function next(byHand) {
        if (!song()) return;
        if (repeat === 'one' && !byHand) {
            try { audio.currentTime = 0; } catch (_) {}
            said = false;
            start();
            return;
        }
        if (at < queue.length - 1) {
            load(at + 1, 0);
            start();
        } else if (repeat === 'all') {
            load(0, 0);
            start();
        } else if (keepPlayingOn() && !song().podcast) {
            keepGoing(byHand);
        } else if (!byHand) {
            // The last one ended: the bar stays, ready to play again.
            audio.pause();
            try { audio.currentTime = 0; } catch (_) {}
            paint();
        }
        keep(true);
    }

    // Keep playing: the queue ended with repeat off, so Krevon radio gives
    // more like what was playing and it goes on after it.
    async function keepGoing(byHand) {
        if (Date.now() - radioAsked < 5000) return;
        radioAsked = Date.now();
        const ids = queue.map(t => t.id).filter(Boolean);
        let more = [];
        try {
            const r = await fetch('/library/music/radio?limit=25&seed=' + ids.slice(-30).join(',') +
                '&exclude=' + ids.slice(-300).join(','), { headers: { accept: 'application/json' } });
            if (r.ok) more = usable(((await r.json()) || {}).tracks.map(fromServer));
        } catch (_) { more = []; }
        if (!more.length) {
            if (!byHand && audio) { audio.pause(); try { audio.currentTime = 0; } catch (_) {} }
            paint();
            return;
        }
        const from = queue.length;
        queue = queue.concat(more);
        if (straight) straight = straight.concat(more);
        load(from, 0);
        start();
        keep(true);
    }

    // ---- Liked ----------------------------------------------------------------
    // What this person likes is the server's (/library/music/liked,
    // 2026-12-17): songs, artists, albums and playlists, for every screen
    // of theirs. Kept here as keys so a + can say whether its song (or a
    // page its artist, album or playlist) is liked. A mark shows at once
    // and is taken back if the server does not keep it. On a server that
    // keeps no Liked nothing is offered.
    function fold(x) {
        let t = String(x == null ? '' : x);
        try { t = t.normalize('NFKD').replace(/[\u0300-\u036f]/g, ''); } catch (_) { /* as it is */ }
        return t.toLowerCase();
    }
    const SEP1 = '\u001f';
    function likedKey(kind, about) {
        about = about || {};
        if (kind === 'song') return 'song:' + about.entry_id;
        if (kind === 'artist') return 'artist:' + fold(about.artist);
        if (kind === 'album') return 'album:' + fold(about.artist) + SEP1 + fold(about.album);
        if (kind === 'playlist') return 'playlist:' + about.playlist_id;
        return '';
    }
    let likedKeys = null, likedData = null, likedAsked = 0, likedAsking = null;
    const likedSending = {};
    function likedTake(d) {
        const keys = {};
        (d.songs || []).forEach(t => { keys[likedKey('song', { entry_id: t.entry_id })] = true; });
        (d.artists || []).forEach(a => { keys[likedKey('artist', { artist: a.artist })] = true; });
        (d.albums || []).forEach(a => { keys[likedKey('album', { artist: a.artist, album: a.album_raw })] = true; });
        (d.playlists || []).forEach(p => { keys[likedKey('playlist', { playlist_id: p.id })] = true; });
        // Marks on their way are not undone by an answer asked for before them.
        Object.keys(likedSending).forEach(k => { if (likedSending[k]) keys[k] = true; else delete keys[k]; });
        // Changed (or the first answer)? The pages are told only then.
        const was = likedKeys ? Object.keys(likedKeys).sort().join('\n') : null;
        likedKeys = keys;
        likedData = d;
        return was !== Object.keys(keys).sort().join('\n');
    }
    function likedTell() {
        try { window.dispatchEvent(new CustomEvent('krevon-music-liked')); } catch (_) { /* an old browser */ }
    }
    const liked = {
        // Has the server answered with a Liked (an older one has none)?
        ready: () => likedKeys !== null,
        has: (kind, about) => !!(likedKeys && likedKeys[likedKey(kind, about)]),
        data: () => likedData,
        // Everything liked, read from the server (again when `fresh`, or
        // after half a minute): resolves to it, or null.
        load: fresh => {
            if (likedAsking) return likedAsking;
            if (!fresh && likedData && Date.now() - likedAsked < 30000) return Promise.resolve(likedData);
            likedAsked = Date.now();
            likedAsking = fetch('/library/music/liked', { headers: { accept: 'application/json' } })
                .then(r => r.ok ? r.json() : null)
                .then(d => {
                    likedAsking = null;
                    if (!d || !Array.isArray(d.songs)) return null;
                    if (likedTake(d)) likedTell();
                    return d;
                })
                .catch(() => { likedAsking = null; return null; });
            return likedAsking;
        },
        // Like this, or no longer: resolves to whether the server kept it.
        set: (kind, about, on) => {
            if (!likedKeys) return Promise.resolve(false);
            const key = likedKey(kind, about);
            if (on) likedKeys[key] = true; else delete likedKeys[key];
            likedSending[key] = !!on;
            likedTell();
            return fetch('/library/music/liked', {
                method: 'POST', headers: { 'content-type': 'application/json' },
                body: JSON.stringify(Object.assign({ kind: kind, on: !!on }, about)),
            }).then(r => r.ok, () => false).then(ok => {
                // A later press for the same thing is the one that stands.
                if (likedSending[key] !== !!on) return ok;
                delete likedSending[key];
                if (!ok) { if (on) delete likedKeys[key]; else likedKeys[key] = true; }
                likedAsked = 0;
                likedTell();
                return ok;
            });
        },
    };
    // The + in the bar and in Now playing: a tick, lit, while the song is liked.
    function paintLike() {
        if (!bar) return;
        const t = song();
        const can = liked.ready() && !!t && t.id != null;
        const on = can && liked.has('song', { entry_id: t.id });
        all('.kmp-like').forEach(btn => {
            btn.hidden = !can;
            if (btn.getAttribute('data-on') !== String(on)) {
                btn.setAttribute('data-on', String(on));
                btn.innerHTML = icon(on ? 'check' : 'plus');
            }
            btn.classList.toggle('on', on);
            btn.title = on ? 'Liked. Remove from Liked' : 'Add to Liked';
            btn.setAttribute('aria-label', btn.title);
            btn.setAttribute('aria-pressed', on ? 'true' : 'false');
        });
    }

    // A song as the server's lists give it (a mix's, a playlist's, a
    // radio's), as the queue holds it.
    function fromServer(t) {
        return {
            uuid: t.uuid, id: t.entry_id != null ? t.entry_id : t.id, path: t.path || t.realpath,
            title: t.track_title || t.title || 'Untitled', artist: t.artist, album: t.album,
            cover: t.art || t.album_art_url || null, duration: t.duration, gain: t.gain,
        };
    }

    function prev() {
        if (!song()) return;
        // Into the song: back to its start. At its start: the one before.
        if (audio.currentTime > 4 || at === 0) {
            try { audio.currentTime = 0; } catch (_) {}
        } else {
            load(at - 1, 0);
            start();
        }
        keep(true);
    }

    function stop() {
        if (audio) { audio.pause(); audio.removeAttribute('src'); try { audio.load(); } catch (_) {} }
        queue = [];
        straight = null;
        at = -1;
        try { sessionStorage.removeItem(KEEP); } catch (_) {}
        paint();
    }

    // ---- lyrics ---------------------------------------------------------
    // From the owner's own files (a .lrc beside the song, or its tags),
    // or looked up when the owner has that on. Timed lyrics follow the
    // song: the line being sung is lit and kept in view.
    async function loadLyrics(t) {
        const path = t && t.path;
        if (path === lyrics.path) return;
        lyrics = { path: path, data: null, lit: -1 };
        if (!path) return;
        const got = await askLyrics(path);
        if (lyrics.path !== path) return;            // the song changed meanwhile
        lyrics.data = got.lyrics;
        if (panel && !panel.hidden) paintSide();
        // The server has just gone to look these up: once more in a while.
        if (got.looking) setTimeout(() => againLyrics(path, 1), 8000);
    }
    async function askLyrics(path) {
        try {
            const r = await fetch('/library/music/lyrics?path=' + encodeURIComponent(path),
                { headers: { accept: 'application/json' } });
            if (!r.ok) return { lyrics: null, looking: false };
            const d = await r.json();
            const has = d && d.lyrics && d.lyrics.lines && d.lyrics.lines.length;
            return { lyrics: has ? d.lyrics : null, looking: !!(d && d.looking) };
        } catch (_) { return { lyrics: null, looking: false }; }
    }
    async function againLyrics(path, n) {
        if (lyrics.path !== path) return;
        const got = await askLyrics(path);
        if (lyrics.path !== path) return;
        if (got.lyrics && (!lyrics.data || (got.lyrics.synced && !lyrics.data.synced))) {
            lyrics.data = got.lyrics;
            if (panel && !panel.hidden) paintSide();
        } else if (n < 2 && got.looking) {
            setTimeout(() => againLyrics(path, n + 1), 15000);
        }
    }
    function tickLyrics(force) {
        if (!panel || panel.hidden || tab !== 'lyrics' || !lyrics.data || !lyrics.data.synced || !audio) return;
        const body = panel.querySelector('.kmpx-body');
        const rows = body.children;
        if (!rows.length) return;
        const now = audio.currentTime;
        let lit = -1;
        for (let i = 0; i < lyrics.data.lines.length; i++) {
            const t0 = lyrics.data.lines[i].t;
            if (t0 != null && t0 <= now + 0.15) lit = i; else if (t0 != null) break;
        }
        if (lit === lyrics.lit && force !== true) return;
        for (let j = 0; j < rows.length; j++) {
            rows[j].classList.toggle('past', j < lit);
            rows[j].classList.toggle('on', j === lit);
        }
        lyrics.lit = lit;
        const row = rows[Math.max(0, lit)];
        if (row) body.scrollTo({ top: Math.max(0, row.offsetTop - body.clientHeight / 2 + row.offsetHeight / 2), behavior: 'smooth' });
    }

    // The queue and the place in it, kept for this tab: the page opened
    // again picks the music up where it was.
    function keep(now) {
        const t = Date.now();
        if (!now && t - lastSaved < 3000) return;
        lastSaved = t;
        try {
            if (!song()) { sessionStorage.removeItem(KEEP); return; }
            sessionStorage.setItem(KEEP, JSON.stringify({
                queue: queue, at: at, straight: straight, repeat: repeat,
                time: audio ? audio.currentTime : 0,
                playing: !!(audio && !audio.paused),
            }));
        } catch (_) { /* private mode: the music stops at the next page */ }
    }

    function resume() {
        if (!onWatch()) return;
        let kept = null;
        try { kept = JSON.parse(sessionStorage.getItem(KEEP) || 'null'); } catch (_) { kept = null; }
        if (!kept || !Array.isArray(kept.queue) || !kept.queue.length) return;
        if (!build()) return;
        queue = usable(kept.queue);
        if (!queue.length) return;
        straight = Array.isArray(kept.straight) ? usable(kept.straight) : null;
        repeat = REPEAT_NEXT.hasOwnProperty(kept.repeat) ? kept.repeat : 'off';
        load(Math.max(0, Math.min(queue.length - 1, kept.at || 0)), Number(kept.time) || 0);
        if (kept.playing) start(true);
    }

    function mediaSession(t, playing) {
        if (!('mediaSession' in navigator) || !t) return;
        try {
            navigator.mediaSession.metadata = new MediaMetadata({
                title: t.title || '', artist: t.artist || '', album: t.album || '',
                artwork: t.cover ? [{ src: sized(t.cover, 480) }] : [],
            });
            navigator.mediaSession.playbackState = playing ? 'playing' : 'paused';
            navigator.mediaSession.setActionHandler('play', start);
            navigator.mediaSession.setActionHandler('pause', () => audio.pause());
            navigator.mediaSession.setActionHandler('previoustrack', prev);
            navigator.mediaSession.setActionHandler('nexttrack', () => next(true));
        } catch (_) { /* not every browser has every part of it */ }
    }

    window.krevonMusic = {
        play: play, playNext: playNext, addToQueue: addToQueue,
        toggle: toggle, next: () => next(true), prev: prev, stop: stop,
        jump: jump, remove: remove, open: open,
        shuffle: setShuffle, repeat: setRepeat,
        playing: () => !!(audio && !audio.paused && song()),
        current: () => song(),
        queue: () => queue.slice(),
        fromServer: fromServer, sized: sized,
        liked: liked,
        holdForVideo: holdForVideo, afterVideo: afterVideo,
    };

    // Pages build themselves after they load: pick the music up once the
    // page frame is there (it says which side this is).
    function whenReady(tries) {
        if (document.querySelector('.app-shell')) { resume(); return; }
        if (tries > 0) setTimeout(() => whenReady(tries - 1), 150);
    }
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', () => whenReady(40));
    } else {
        whenReady(40);
    }
})();
