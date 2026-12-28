// Krevon PPV channel — the movie rental browser a TV shows on the PPV
// station (/static/ppv/ppv.html?variation=krevon; the player adds
// &channel=N).
//
// The remote drives it with keydown events on the document: real keys
// on Linux, synthetic ones from the Mac app (WebChannelController).
//   ◀ / ▶ (or PageDown / PageUp)   previous / next movie;
//                                   pressed twice quickly: previous / next letter
//   ▲ / ▼                           previous / next genre
//   Enter                           details, then rent / resume / start over
//   Escape / Backspace              close the details
//   P / Play                        search (2026-12-06; it stopped the slideshow)
//
// Server calls (all relative to the page's own host, i.e. the player):
//   GET  ppv/{channel}?variation=…  the movies
//   GET  ppv/credits/status         this week's credits (every 15 s)
//   GET  player/status              which channel, when the URL has none
//   GET  /watch-progress/{uuid}     the household's saved spot in a movie
//   POST /ppv/{channel}/play_file   rent (or replay) and play; 402 = no credits
//   GET  music_playlist.json        background music
//
// Other URL parameters: duration (ms per movie, default 10000), css (an
// extra stylesheet), bg (background picture), bg_color.
(() => {
    'use strict';

    // Set while the page is closing: a request cut off by that is no error.
    let pageLeaving = false;
    window.addEventListener('pagehide', () => { pageLeaving = true; });
    window.addEventListener('beforeunload', () => { pageLeaving = true; });
    // A page the browser keeps and shows again (back/forward cache) is not
    // leaving any more (review 2026-12-05).
    window.addEventListener('pageshow', () => { pageLeaving = false; });

    const ALL_GENRES = 'All Genres';
    const MY_LIST = 'My List';
    const TWICE_MS = 400;            // second press inside this = letter jump
    const SWAP_MS = 500;             // poster leaves, then the next one arrives
    const CREDITS_EVERY_MS = 15000;
    const REMEMBER_MS = 6 * 3600 * 1000;
    // A minute without a press (and no rent card open): the slideshow
    // goes on again, as a channel left alone should (2026-12-06; it used
    // to stay stopped for the rest of the visit after a single press).
    const IDLE_RESUME_MS = 60000;
    const MUSIC_VOLUME = 0.3;
    const BROWSING_KEYS = ['PageUp', 'PageDown', 'ArrowLeft', 'ArrowRight',
                           'ArrowUp', 'ArrowDown', 'Enter'];

    const el = (id) => document.getElementById(id);
    const api = () => window.krevonApi;
    const pageReady = () => { if (window.krevonPageReady) window.krevonPageReady(); };

    const nameOf = (movie) => (movie && ((movie.nfo && movie.nfo.title) || movie.filename)) || '';
    const initialOf = (movie) => nameOf(movie).toUpperCase().charAt(0);
    /** Lower case, no accents, letters/digits/spaces only: "Amélie: Part 2"
     *  and "amelie part 2" are the same words. */
    const folded = (text) => String(text || '').normalize('NFD')
        .replace(/[\u0300-\u036f]/g, '').toLowerCase()
        .replace(/[^a-z0-9]+/g, ' ').trim();

    function escapeHtml(text) {
        const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;' };
        return String(text == null ? '' : text).replace(/[&<>"']/g, (ch) => map[ch]);
    }

    /** Appends <link rel=stylesheet>; calls onLoad / onFail when it settles. */
    function stylesheet(href, onLoad, onFail) {
        const sheet = Object.assign(document.createElement('link'), { rel: 'stylesheet', href });
        if (onLoad) sheet.addEventListener('load', onLoad);
        if (onFail) sheet.addEventListener('error', onFail);
        document.head.appendChild(sheet);
    }

    /** "1:07:12" or "47:12". */
    function clockText(seconds) {
        const s = Math.max(0, Math.floor(seconds || 0));
        const two = (n) => String(n).padStart(2, '0');
        const h = Math.floor(s / 3600);
        const m = Math.floor((s % 3600) / 60);
        return h > 0 ? `${h}:${two(m)}:${two(s % 60)}` : `${m}:${two(s % 60)}`;
    }

    class PpvChannel {
        constructor(opts) {
            this.opts = opts;

            this.stage = el('stage');
            this.backdrop = el('backdrop');
            this.boot = el('boot');
            this.poster = el('poster');
            this.posterMissing = el('posterMissing');
            this.bannerTitle = el('bannerTitle');
            this.bannerMeta = el('bannerMeta');
            this.bannerPlot = el('bannerPlot');
            this.railCount = el('railCount');
            this.railGenre = el('railGenre');
            this.music = el('music');

            this.sheet = {
                root: el('sheet'), art: el('sheetArt'), title: el('sheetTitle'),
                meta: el('sheetMeta'), plot: el('sheetPlot'), price: el('sheetPrice'),
                play: el('btnPlay'), restart: el('btnRestart'), list: el('btnList'), cancel: el('btnCancel'),
            };

            this.catalog = [];        // every movie on the channel
            this.view = [];           // the movies of the chosen genre
            this.genres = [ALL_GENRES];
            this.genreAt = 0;
            this.at = 0;              // position in this.view
            this.direction = 'up';    // 'up' = forwards, 'down' = backwards

            this.slideTimer = null;
            this.handsOn = false;     // someone has the remote: no slideshow for now
            this.idleTimer = null;    // the slideshow comes back after IDLE_RESUME_MS
            this.credits = null;
            this.creditsTimer = null;

            this.searchOpen = false;
            this.searchQuery = '';
            this.searchZone = 'keys';   // 'keys' | 'results'
            this.searchKb = null;       // the Krevon keyboard while searching
            this.searchHits = [];       // the movies matching the query
            this.searchAt = 0;          // the focused result
            this.searchCols = 1;        // results per row, from the layout
            this.searchWords = null;    // the words of the matches on screen, if any

            this.sheetOpen = false;
            this.sheetBusy = false;
            this.sheetFocus = 'play'; // 'play' | 'restart' | 'cancel'
            this.savedAt = 0;         // seconds into the movie the sheet is for
            this.savedLength = 0;

            this.lastPress = { next: 0, prev: 0 };
            this.pressTimer = { next: null, prev: null };

            this.tracks = [];
            this.track = 0;
        }

        async start() {
            // Pay-Per-View off (Movies on, 2026-12-12): this channel is the
            // Movies hub, a page of its own. The server says which look.
            try {
                if (this.toMoviesWhenOff(await api().get('ppv/credits/status'))) return;
            } catch (_) { /* no answer: the rental channel, as before */ }
            await this.useTheme(this.opts.variation);
            await this.loadCatalog();
            await this.loadPlaylist();
            document.addEventListener('keydown', (e) => this.onKey(e));
            el('searchPill').addEventListener('click', () => { this.takeRemote(); this.openSearch(); });
            this.applyLookParams();
            this.startMusic();
            this.runSlideshow();
            pageReady();
            this.watchCredits();
        }

        /** The Movies hub takes the channel when the server's look is
         *  "movies" (a server from before says nothing: the rental channel). */
        toMoviesWhenOff(status) {
            if (!status || status.look !== 'movies') return false;
            location.replace(`/static/movies_tv.html?channel=${encodeURIComponent(this.opts.channel || '')}`);
            return true;
        }

        // ---- look ----------------------------------------------------

        /** themes/<name>.css; an unknown name falls back to krevon. */
        useTheme(name) {
            return new Promise((done) => {
                stylesheet(`themes/${name}.css?v=20261212d`, done, () => {
                    console.warn(`PPV theme "${name}" not found, falling back to krevon.`);
                    if (name === 'krevon') done();
                    else this.useTheme('krevon').then(done);
                });
            });
        }

        applyLookParams() {
            if (this.opts.bg) {
                this.backdrop.style.backgroundImage = `url(${this.opts.bg})`;
            } else if (this.opts.bgColor) {
                this.stage.style.background = this.opts.bgColor;
            }
            const extra = this.opts.css;
            if (extra) stylesheet(extra, null, () => console.warn('Failed to load CSS override:', extra));
        }

        fail(message) {
            this.boot.classList.remove('is-done');
            this.boot.innerHTML = '';
            const text = document.createElement('div');
            text.className = 'boot-text boot-error';
            text.textContent = `Error: ${message}`;
            this.boot.appendChild(text);
        }

        // ---- catalog and genres ----------------------------------------

        async loadCatalog() {
            if (!this.opts.channel) {
                this.fail('No channel number specified');
                return;
            }
            let path = `ppv/${this.opts.channel}`;
            if (this.opts.variation && this.opts.variation !== 'modern') {
                path += `?variation=${encodeURIComponent(this.opts.variation)}`;
            }
            try {
                const answer = await api().get(path);
                this.catalog = answer.contents || [];
                this.view = this.catalog;
                await this.loadPersonLists();
                this.nameLists();
                this.genreAt = 0;
                this.railGenre.textContent = ALL_GENRES;
                this.boot.classList.add('is-done');
                if (!this.view.length) {
                    this.fail('No movies to rent yet');
                    return;
                }
                const back = this.lastWatched();
                if (back >= 0) { this.handsOn = true; this.armIdle(); }
                this.show(back >= 0 ? back : 0);
            } catch (err) {
                console.error('Error loading PPV content:', err);
                this.fail(`Failed to load content: ${err.message || 'Unknown error'}`);
            }
        }

        /** This person's My List and their "Because you watched …" rows
         *  (2026-12-12, as TV Shows has): lists of their own among the
         *  genres. A server from before, or no answer: none. */
        async loadPersonLists() {
            this.byUuid = {};
            this.catalog.forEach((m) => { if (m.entry_uuid) this.byUuid[m.entry_uuid] = m; });
            const ask = async (path) => {
                try {
                    const res = await fetch(path, { credentials: 'same-origin' });
                    return res.ok ? await res.json() : null;
                } catch (_) { return null; }
            };
            const [mine, forYou] = await Promise.all([ask('/library/movies/my-list'), ask('/library/movies/for-you')]);
            this.myList = ((mine && mine.movies) || []).filter((u) => this.byUuid[u]);
            this.because = ((forYou && forYou.rows) || [])
                .map((r) => ({ name: r.title, movies: (r.movies || []).filter((u) => this.byUuid[u]) }))
                .filter((r) => r.name && r.movies.length >= 3);
        }

        /** The lists Up and Down step through: All Genres, My List (when it
         *  holds something), the "Because you watched" rows, then the genres. */
        nameLists() {
            const found = new Set();
            this.catalog.forEach((m) => (m.genres || []).forEach((g) => { if (g) found.add(g); }));
            this.special = {};
            if (this.myList && this.myList.length) this.special[MY_LIST] = this.myList;
            (this.because || []).forEach((r) => { this.special[r.name] = r.movies; });
            this.genres = [ALL_GENRES, ...Object.keys(this.special), ...[...found].sort((a, b) => a.localeCompare(b))];
        }

        /** The movies of a list by its name. */
        moviesOf(name) {
            if (name === ALL_GENRES) return this.catalog;
            const own = this.special && this.special[name];
            if (own) return own.map((u) => this.byUuid[u]).filter(Boolean);
            return this.catalog.filter((m) => (m.genres || []).includes(name));
        }

        onMyList(movie) {
            return !!(movie && movie.entry_uuid && (this.myList || []).includes(movie.entry_uuid));
        }

        /** Put the movie on this person's My List, or take it off. */
        async toggleMyList(movie) {
            if (!movie || !movie.entry_uuid) return;
            const on = !this.onMyList(movie);
            try {
                const res = await fetch(`/library/movies/${encodeURIComponent(movie.entry_uuid)}/my-list`,
                    { method: on ? 'PUT' : 'DELETE', credentials: 'same-origin' });
                if (!res.ok) return;
                const got = await res.json();
                this.myList = ((got && got.movies) || []).filter((u) => this.byUuid[u]);
            } catch (_) { return; }
            // The lists' names change with it; the one on screen stays.
            const shown = this.genres[this.genreAt];
            this.nameLists();
            const at = this.genres.indexOf(shown);
            this.genreAt = at >= 0 ? at : 0;
            this.paintSheetList(movie);
        }

        paintSheetList(movie) {
            const b = this.sheet.list;
            b.hidden = !(movie && movie.entry_uuid);
            b.textContent = this.onMyList(movie) ? '✓ On My List' : '＋ My List';
        }

        /** ▲▼ step through the lists, both ways round; from a search's
         *  matches, either one goes back to All Genres. */
        stepGenre(step) {
            const n = this.genres.length;
            if (this.searchWords !== null) {
                this.genreAt = 0;
                this.searchWords = null;
            } else {
                if (n <= 1) return;
                this.genreAt = (((this.genreAt + step) % n) + n) % n;
            }
            const genre = this.genres[this.genreAt];
            this.view = this.moviesOf(genre);
            this.railGenre.textContent = genre || ALL_GENRES;
            this.stopSlideshow();
            if (this.view.length) this.show(0);
            this.runSlideshow();
        }

        // ---- the movie on screen -----------------------------------------

        current() { return this.view[this.at]; }

        /** The year (and length) and up to three genres, each in a pill. */
        paintMeta(target, info, genres) {
            const parts = [String(info || '').trim(), ...(genres || []).slice(0, 3)].filter((x) => x);
            target.innerHTML = parts.map((x) => `<span class="pill">${escapeHtml(x)}</span>`).join('');
        }

        /** The posters of the movie before and the one after, beside the
         *  one on show (none when the list is one movie long). */
        paintNeighbours(index) {
            const n = this.view.length;
            [['posterPrev', -1], ['posterNext', 1]].forEach(([id, step]) => {
                const img = el(id);
                if (!img) return;
                const other = n > 2 || (n === 2 && step === 1) ? this.view[(index + step + n) % n] : null;
                if (other && other.has_image && other.image_url) {
                    if (img.getAttribute('src') !== other.image_url) img.src = other.image_url;
                    img.classList.add('is-shown');
                } else {
                    img.classList.remove('is-shown');
                }
            });
        }

        show(index) {
            if (index < 0 || index >= this.view.length) return;
            this.at = index;
            const movie = this.view[index];
            const nfo = movie.nfo || {};

            this.railCount.textContent = `${index + 1} / ${this.view.length}`;
            this.bannerTitle.textContent = nameOf(movie);
            this.paintMeta(this.bannerMeta, nfo.info, movie.genres);
            this.bannerPlot.textContent = nfo.description || '';
            this.paintNeighbours(index);

            const wide = movie.backdrop_url || movie.image_url;
            this.backdrop.style.backgroundImage = wide ? `url("${wide}")` : '';
            el('ownedTag').classList.toggle('is-shown', !!movie.rented);

            const img = this.poster;
            if (!(movie.has_image && movie.image_url)) {
                img.classList.remove('is-shown');
                img.style.display = 'none';
                this.posterMissing.classList.add('is-shown');
                return;
            }
            const forwards = this.direction === 'up';
            img.classList.add(forwards ? 'leave-up' : 'leave-down');
            setTimeout(() => {
                const arrive = forwards ? 'enter-up' : 'enter-down';
                img.classList.remove('is-shown', 'leave-up', 'leave-down', 'enter-up', 'enter-down');
                img.src = movie.image_url;
                img.classList.add(arrive);
                img.style.display = 'block';
                this.posterMissing.classList.remove('is-shown');
                void img.offsetHeight;          // let the start position paint first
                img.classList.remove(arrive);
                img.classList.add('is-shown');
                img.onerror = () => {
                    console.warn('Failed to load image:', movie.image_url);
                    img.classList.remove('is-shown');
                    img.style.display = 'none';
                    this.posterMissing.classList.add('is-shown');
                };
            }, SWAP_MS);
        }

        next() {
            if (!this.view.length) return;
            this.direction = 'up';
            this.show((this.at + 1) % this.view.length);
        }

        previous() {
            if (!this.view.length) return;
            this.direction = 'down';
            this.show((this.at - 1 + this.view.length) % this.view.length);
        }

        /** First movie after this one whose title starts with another letter. */
        nextLetter() {
            if (!this.view.length) return;
            const letter = initialOf(this.current());
            let target = 0;
            for (let i = this.at + 1; i < this.view.length; i++) {
                if (initialOf(this.view[i]) !== letter) { target = i; break; }
            }
            this.direction = 'up';
            this.show(target);
            this.runSlideshow();
        }

        /** Start of this letter; from there, start of the letter before. */
        previousLetter() {
            if (!this.view.length) return;
            const startOfRun = (i) => {
                while (i > 0 && initialOf(this.view[i - 1]) === initialOf(this.view[i])) i--;
                return i;
            };
            const runStart = startOfRun(this.at);
            const target = runStart < this.at ? runStart
                : runStart > 0 ? startOfRun(runStart - 1)
                : this.view.length - 1;
            this.direction = 'down';
            this.show(target);
            this.runSlideshow();
        }

        // ---- search --------------------------------------------------------
        // The Search pill (▲ from All Genres, then OK). Picking a movie
        // makes the matches the list ◀▶ steps through, the rail showing the
        // words searched for; ▲ or ▼ goes back to All Genres.

        openSearch() {
            this.searchOpen = true;
            this.searchQuery = '';
            this.searchZone = 'keys';
            this.stopSlideshow();
            const panel = el('search');
            // Shown before the results are drawn: the grid's columns come
            // from the layout, and a web view can skip images first laid out
            // while hidden (the TV Shows page found that).
            panel.classList.add('is-shown');
            panel.setAttribute('aria-hidden', 'false');
            this.searchKb = window.KrevonKeyboard.create({
                field: el('searchField'), row: el('searchRow'), kind: 'search', prompt: 'Movie title',
                onText: (q) => { this.searchQuery = q; this.searchChanged(); },
            });
            this.searchChanged();
        }

        /** The keyboard's typing done with (the search closed or a movie picked). */
        dropSearchKb() {
            if (this.searchKb) { this.searchKb.close(); this.searchKb = null; }
        }

        /** Back without picking: the list as it was. */
        closeSearch() {
            const panel = el('search');
            panel.classList.remove('is-shown');
            panel.setAttribute('aria-hidden', 'true');
            this.searchOpen = false;
            this.dropSearchKb();
            this.armIdle();
        }

        /** The movies whose titles hold every word typed, in channel order. */
        matches(query) {
            const words = folded(query).split(' ').filter(Boolean);
            if (!words.length) return this.catalog.slice();
            return this.catalog.filter((movie) => {
                const title = ` ${folded(nameOf(movie))} `;
                return words.every((w) => title.includes(` ${w}`));
            });
        }

        searchChanged() {
            this.searchHits = this.matches(this.searchQuery);
            this.searchAt = 0;
            const n = this.searchHits.length;
            el('searchHead').textContent = this.searchQuery
                ? `${n} ${n === 1 ? 'movie' : 'movies'}`
                : `All ${n} ${n === 1 ? 'movie' : 'movies'}`;
            const grid = el('searchGrid');
            grid.innerHTML = n ? this.searchHits.map((movie, i) => {
                const art = movie.has_image && movie.image_url
                    ? `<img src="${escapeHtml(movie.image_url)}" alt="" loading="lazy">`
                    : `<span class="search-noart">${escapeHtml(initialOf(movie))}</span>`;
                return `<div class="search-hit" data-i="${i}"><div class="search-art">${art}</div>` +
                    `<div class="search-title">${escapeHtml(nameOf(movie))}</div></div>`;
            }).join('') : `<div class="search-none">No movies match “${escapeHtml(this.searchQuery)}”</div>`;
            grid.scrollTop = 0;
            const cells = [...grid.querySelectorAll('.search-hit')];
            cells.forEach((cell) => cell.addEventListener('click', () => {
                this.searchAt = Number(cell.dataset.i);
                this.pickSearchHit();
            }));
            // Results per row: the cells sharing the first one's top.
            this.searchCols = Math.max(1, cells.filter((c) => c.offsetTop === (cells[0] || c).offsetTop).length);
            if (!n && this.searchZone === 'results') this.searchZone = 'keys';
            this.paintSearch();
        }

        paintSearch() {
            if (this.searchKb) this.searchKb.active(this.searchZone === 'keys');
            const cells = el('searchGrid').querySelectorAll('.search-hit');
            cells.forEach((cell, i) => cell.classList.toggle('is-focus', this.searchZone === 'results' && i === this.searchAt));
            if (this.searchZone === 'results' && cells[this.searchAt]) {
                cells[this.searchAt].scrollIntoView({ block: 'nearest', behavior: 'smooth' });
            }
        }

        /** A movie picked: its matches become the list on screen. */
        pickSearchHit() {
            const movie = this.searchHits[this.searchAt];
            if (!movie) return;
            const query = this.searchQuery.trim();
            const panel = el('search');
            panel.classList.remove('is-shown');
            panel.setAttribute('aria-hidden', 'true');
            this.searchOpen = false;
            this.dropSearchKb();
            this.genreAt = 0;
            if (query) {
                this.view = this.searchHits;
                this.searchWords = query;
                this.railGenre.textContent = `“${query}”`;
            } else {
                this.view = this.catalog;
                this.searchWords = null;
                this.railGenre.textContent = ALL_GENRES;
            }
            this.direction = 'up';
            this.show(this.view.indexOf(movie));
            this.armIdle();
        }

        /** The keys while searching: left/right/OK on the row (and typing,
         *  Backspace, Play/Pause); down into the matches and up from their
         *  top row back; Back from the matches to the keys, from the keys out. */
        searchKey(e) {
            this.takeRemote();
            if (this.searchZone === 'keys') {
                if (e.key === 'Escape') { e.preventDefault(); this.closeSearch(); return; }
                if (e.key === 'ArrowDown' || e.key === 'PageDown') {
                    e.preventDefault();
                    if (this.searchHits.length) { this.searchZone = 'results'; this.searchAt = 0; this.paintSearch(); }
                    return;
                }
                if (e.key === 'ArrowUp') { e.preventDefault(); return; }
                if (this.searchKb && this.searchKb.key(e)) e.preventDefault();
                return;   // everything else is swallowed while searching
            }
            const cols = this.searchCols;
            const n = this.searchHits.length;
            e.preventDefault();
            switch (e.key) {
                case 'Escape': case 'PageUp': case 'Backspace':
                    this.searchZone = 'keys'; break;
                case 'Enter': this.pickSearchHit(); return;
                case 'ArrowLeft': if (this.searchAt % cols > 0) this.searchAt -= 1; break;
                case 'ArrowRight': if (this.searchAt % cols < cols - 1 && this.searchAt + 1 < n) this.searchAt += 1; break;
                case 'ArrowUp': if (this.searchAt - cols >= 0) this.searchAt -= cols; else this.searchZone = 'keys'; break;
                case 'ArrowDown': if (this.searchAt + cols < n) this.searchAt += cols; break;
                default: return;
            }
            this.paintSearch();
        }

        // ---- slideshow ---------------------------------------------------

        runSlideshow() {
            this.stopSlideshow();
            if (this.handsOn) return;
            this.slideTimer = setInterval(() => this.next(), this.opts.slideMs);
        }

        stopSlideshow() {
            if (this.slideTimer) clearInterval(this.slideTimer);
            this.slideTimer = null;
        }

        takeRemote() {
            this.handsOn = true;
            this.stopSlideshow();
            this.armIdle();
        }

        /** The slideshow again after a minute without a press, unless the
         *  rent card or the search is open. */
        armIdle() {
            if (this.idleTimer) clearTimeout(this.idleTimer);
            this.idleTimer = null;
            this.idleTimer = setTimeout(() => {
                this.idleTimer = null;
                if (this.sheetOpen || this.searchOpen) { this.armIdle(); return; }
                this.handsOn = false;
                this.runSlideshow();
            }, IDLE_RESUME_MS);
        }

        // ---- back to the movie you were on --------------------------------
        // Remembered per channel when a movie starts; the channel reopens on
        // it for six hours (after the movie, or after backing out of it once
        // the rental has stuck). Backing out early refunds the credit: the
        // movie is no longer rented, and the channel forgets it (2026-12-06).

        rememberKey() { return `krevon.ppv.last.${this.opts.channel}`; }

        remember(movie) {
            try {
                localStorage.setItem(this.rememberKey(),
                    JSON.stringify({ filename: movie.filename, at: Date.now() }));
            } catch (_) { /* no storage: the channel starts at the top */ }
        }

        lastWatched() {
            try {
                const saved = JSON.parse(localStorage.getItem(this.rememberKey()) || 'null');
                if (!saved || !saved.filename) return -1;
                if (Date.now() - Number(saved.at || 0) > REMEMBER_MS) return -1;
                const at = this.view.findIndex((m) => m.filename === saved.filename);
                const creditsOff = this.credits && this.credits.enabled === false;
                if (at >= 0 && !this.view[at].rented && !creditsOff) {
                    localStorage.removeItem(this.rememberKey());
                    return -1;
                }
                return at;
            } catch (_) {
                return -1;
            }
        }

        // ---- remote --------------------------------------------------------

        /** One press: a step after TWICE_MS. Two quick presses: a letter jump. */
        pressed(which) {
            const now = Date.now();
            if (now - this.lastPress[which] < TWICE_MS) {
                clearTimeout(this.pressTimer[which]);
                this.pressTimer[which] = null;
                this.lastPress[which] = 0;
                if (which === 'next') this.nextLetter(); else this.previousLetter();
                return;
            }
            this.lastPress[which] = now;
            this.pressTimer[which] = setTimeout(() => {
                this.pressTimer[which] = null;
                if (which === 'next') this.next(); else this.previous();
                this.runSlideshow();
            }, TWICE_MS);
        }

        onKey(e) {
            if (BROWSING_KEYS.includes(e.key)) this.takeRemote();

            if (this.searchOpen) {
                this.searchKey(e);
                return;
            }

            if (this.sheetOpen) {
                const actions = {
                    ArrowLeft: () => this.moveSheetFocus(-1),
                    ArrowRight: () => this.moveSheetFocus(1),
                    Enter: () => this.pressSheetButton(),
                    Escape: () => this.closeSheet(),
                    Backspace: () => this.closeSheet(),
                };
                // Everything else is swallowed while the details are up.
                if (actions[e.key]) { e.preventDefault(); actions[e.key](); }
                return;
            }

            switch (e.key) {
                case 'PageUp':
                case 'ArrowRight':
                    e.preventDefault(); this.pressed('next'); break;
                case 'PageDown':
                case 'ArrowLeft':
                    e.preventDefault(); this.pressed('prev'); break;
                case 'ArrowUp':
                    e.preventDefault(); this.stepGenre(-1); break;
                case 'ArrowDown':
                    e.preventDefault(); this.stepGenre(1); break;
                case 'Enter':
                    e.preventDefault(); this.openSheet(); break;
                // Play/Pause (the remote's, a keyboard's P): search, from any
                // genre (2026-12-06). It used to stop the slideshow,
                // which now comes back by itself.
                case 'p':
                case 'P':
                case 'MediaPlayPause':
                    e.preventDefault(); this.takeRemote(); this.openSearch(); break;
                default:
                    break;
            }
        }

        // ---- details sheet -------------------------------------------------

        /** Saved spot in seconds, or 0 (none, finished, barely started, error). */
        async savedSpot(movie) {
            this.savedLength = 0;
            if (!movie || !movie.entry_uuid) return 0;
            const stop = new AbortController();
            const timer = setTimeout(() => stop.abort(), 2500);
            try {
                const res = await fetch(`/watch-progress/${encodeURIComponent(movie.entry_uuid)}`,
                    { credentials: 'same-origin', signal: stop.signal });
                if (!res.ok) return 0;
                const p = await res.json();
                const pos = Number(p.position_seconds || 0);
                if (p.completed_at || p.completed || pos <= 10) return 0;
                this.savedLength = Number(p.duration_seconds || 0);
                return pos;
            } catch (_) {
                return 0;
            } finally {
                clearTimeout(timer);
            }
        }

        async openSheet() {
            const movie = this.current();
            if (!movie || this.sheetBusy) return;
            this.sheetBusy = true;
            let spot = 0;
            try { spot = await this.savedSpot(movie); } finally { this.sheetBusy = false; }
            this.savedAt = spot;

            // Rented this week and nothing to resume: play straight away.
            if (movie.rented && !spot) {
                this.play(this.savedAt);
                return;
            }

            const s = this.sheet;
            const nfo = movie.nfo || {};
            s.title.textContent = nameOf(movie);
            this.paintMeta(s.meta, nfo.info, movie.genres);
            s.plot.textContent = nfo.description || '';
            s.art.style.backgroundImage = movie.image_url ? `url("${movie.image_url}")` : '';

            const cost = Number(movie.credits_cost || 1);
            const have = this.credits ? String(Number(this.credits.remaining)) : '?';
            const price = `Renting this title costs <strong>${cost}</strong> ` +
                `${cost === 1 ? 'credit' : 'credits'}. You have <strong>${have}</strong> remaining this week.`;
            if (spot) {
                const at = clockText(spot);
                const minsLeft = this.savedLength > spot ? Math.round((this.savedLength - spot) / 60) : 0;
                const stopped = `You stopped at <strong>${at}</strong>` + (minsLeft > 0 ? ` — ${minsLeft} min left.` : '.');
                s.price.innerHTML = movie.rented
                    ? `${stopped} Already rented this week — no charge.`
                    : `${stopped} ${price}`;
                s.play.textContent = movie.rented ? `▶ Resume ${at}` : `▶ Rent & resume ${at}`;
                s.restart.textContent = movie.rented ? '↺ Start over' : '↺ Rent & start over';
                s.restart.hidden = false;
            } else {
                s.price.innerHTML = price;
                s.play.textContent = cost === 1 ? '▶ Rent — 1 credit' : `▶ Rent — ${cost} credits`;
                s.restart.hidden = true;
            }

            this.paintSheetList(movie);
            this.sheetFocus = 'play';
            this.paintSheetFocus();
            this.stopSlideshow();
            s.root.classList.add('is-shown');
            s.root.setAttribute('aria-hidden', 'false');
            this.sheetOpen = true;
        }

        closeSheet() {
            if (!this.sheetOpen) return;
            this.sheet.root.classList.remove('is-shown');
            this.sheet.root.setAttribute('aria-hidden', 'true');
            this.sheetOpen = false;
            this.runSlideshow();
            if (this.handsOn) this.armIdle();   // a fresh minute after the card
        }

        sheetButtons() {
            const order = this.savedAt ? ['play', 'restart'] : ['play'];
            if (!this.sheet.list.hidden) order.push('list');
            return [...order, 'cancel'];
        }

        moveSheetFocus(step) {
            const order = this.sheetButtons();
            const i = Math.max(0, order.indexOf(this.sheetFocus));
            this.sheetFocus = order[Math.min(order.length - 1, Math.max(0, i + step))];
            this.paintSheetFocus();
        }

        paintSheetFocus() {
            ['play', 'restart', 'list', 'cancel'].forEach((name) =>
                this.sheet[name].classList.toggle('is-focus', this.sheetFocus === name));
        }

        pressSheetButton() {
            if (this.sheetFocus === 'cancel') {
                this.closeSheet();
                return;
            }
            if (this.sheetFocus === 'list') {
                this.toggleMyList(this.current());   // the card stays up
                return;
            }
            const from = this.sheetFocus === 'restart' ? 0 : this.savedAt;
            this.closeSheet();
            this.play(from);
        }

        // ---- renting and playing -------------------------------------------
        // (pageLeaving is set as the page goes; see the top of the file.)

        async play(fromSeconds) {
            const movie = this.current();
            if (!movie) return;
            this.remember(movie);
            this.stopSlideshow();
            try {
                // Plain fetch, not krevonApi: a 402 (no credits) must be seen here.
                const res = await fetch(`/ppv/${this.opts.channel}/play_file`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        file_path: movie.video_path,
                        entry_uuid: movie.entry_uuid || null,
                        resume_seconds: Number(fromSeconds) || 0,
                    }),
                });
                if (res.status === 402) {
                    let why = 'Credits refresh Monday';
                    try {
                        const body = await res.json();
                        if (body && body.detail) why = body.detail;
                    } catch (_) { /* keep the default text */ }
                    this.showNoCredits(why);
                    this.refreshCredits();
                    this.runSlideshow();
                    return;
                }
                if (!res.ok) throw new Error(`HTTP ${res.status}: ${await res.text()}`);
                this.refreshCredits();
            } catch (err) {
                // The TV took the rental and closed this page while the
                // answer was on its way: that cancels the request, and
                // is no error (2026-12-05, a rental on a household TV).
                if (pageLeaving) return;
                console.error('Error sending play command:', err);
                alert(`Failed to play: ${err.message}\n\nPress OK to resume slideshow.`);
                this.runSlideshow();
            }
        }

        showNoCredits(why) {
            const panel = el('broke');
            if (why) el('brokeNote').textContent = why;
            panel.classList.add('is-shown');
            setTimeout(() => panel.classList.remove('is-shown'), 4000);
        }

        // ---- credits -------------------------------------------------------

        watchCredits() {
            this.refreshCredits();
            clearInterval(this.creditsTimer);
            this.creditsTimer = setInterval(() => this.refreshCredits(), CREDITS_EVERY_MS);
        }

        async refreshCredits() {
            try {
                this.credits = await api().get('ppv/credits/status');
            } catch (err) {
                console.warn('PPV credits status failed:', err);
                return;
            }
            const c = this.credits;
            if (!c) return;
            if (this.toMoviesWhenOff(c)) return;      // switched off while this page was up
            el('walletCount').textContent = `${c.remaining} / ${c.total_allowance}`;
            const pill = el('walletPill');
            pill.classList.toggle('is-empty', c.remaining === 0);
            pill.classList.toggle('is-low', c.remaining > 0 && c.remaining <= 1);
        }

        // ---- background music ---------------------------------------------

        async loadPlaylist() {
            try {
                const res = await fetch('music_playlist.json');
                if (!res.ok) throw new Error(`HTTP ${res.status}`);
                this.tracks = (await res.json()).music_files || [];
            } catch (err) {
                console.warn('Failed to load music playlist:', err);
                this.tracks = [];
            }
        }

        startMusic() {
            if (!this.music || !this.tracks.length) return;
            this.music.volume = MUSIC_VOLUME;
            this.music.addEventListener('ended', () => this.playTrack(this.track + 1));
            this.music.addEventListener('error', () => {
                console.warn('Error loading music track:', this.tracks[this.track]);
                this.playTrack(this.track + 1);
            });
            this.playTrack(0);
        }

        playTrack(index) {
            this.track = index % this.tracks.length;
            // One track loops on its own, without the gap of loading it
            // again (the channel's music is one seamless loop since
            // 2026-11-28); several play in turn.
            this.music.loop = this.tracks.length === 1;
            this.music.src = this.tracks[this.track];
            this.music.play().catch((err) => console.warn('Background music autoplay failed:', err));
        }
    }

    async function channelFromPlayer() {
        try {
            const status = await api().get('player/status');
            return status && status.channel_number ? String(status.channel_number) : null;
        } catch (err) {
            console.warn('PPV could not auto-detect channel:', err);
            return null;
        }
    }

    // The time, in the bar.
    function tickClock() {
        const at = document.getElementById('clock');
        if (!at) return;
        const d = new Date();
        const h = d.getHours() % 12 || 12;
        at.textContent = `${h}:${String(d.getMinutes()).padStart(2, '0')} ${d.getHours() >= 12 ? 'PM' : 'AM'}`;
    }
    tickClock();
    setInterval(tickClock, 15000);

    async function boot() {
        // The TV's person first (asked the first time): resume and what's
        // half-watched are theirs (profiles, 2026-12-10). The chip beside
        // Search shows who; switching is in TV Shows or Music (one person
        // per TV), as Up and Down here are the genres.
        if (window.KrevonProfile) {
            const wallet = document.getElementById('wallet');
            // Before the time, as on TV Shows and Music.
            if (wallet) wallet.insertBefore(window.KrevonProfile.chip('person-pill'), document.getElementById('clock'));
            await window.KrevonProfile.ready();
        }
        const q = new URLSearchParams(location.search);
        const variation = q.get('variation') || 'krevon';
        const channel = q.get('channel') || await channelFromPlayer();
        const ppv = new PpvChannel({
            channel: channel ? parseInt(channel, 10) : null,
            variation,
            css: q.get('css') || null,
            bg: q.get('bg') || null,
            bgColor: q.get('bg_color') || null,
            slideMs: parseInt(q.get('duration'), 10) || 10000,
        });
        if (!channel) {
            await ppv.useTheme(variation);
            ppv.fail('No channel specified. Please add ?channel=XX to the URL');
            return;
        }
        await ppv.start();
    }

    document.addEventListener('DOMContentLoaded', () => {
        boot().catch((err) => console.error('PPV channel failed to start:', err)).finally(pageReady);
    });
})();
