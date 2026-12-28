/* Krevon Music — P1 (browse + play). Player-origin; same-origin
   /library/music/* (synced DB) for browse, /player/music/* for
   playback. d-pad nav via web_key keydown bridge. */
(function () {
  "use strict";
  var API = "";                       // same-origin (player)
  var nav = [];                       // history stack of render fns
  var focusables = [];                // current focusable els (with r,c)
  var fi = 0;                         // focus index
  var queue = [];                     // current play queue [{path,title,artist,album,art}]
  var npPos = -1;

  // ---- helpers --------------------------------------------------------
  function el(tag, cls, txt) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (txt != null) e.textContent = txt;
    return e;
  }
  // Inline vector transport icons (square viewBox, fill=currentColor).
  // Font glyphs render as stretched color-emoji in the Qt WebView;
  // SVG paths scale crisply and inherit the text color.
  var ICO = {
    play:  ["M8 5v14l11-7z"],
    pause: ["M6 5h3.5v14H6z", "M14.5 5H18v14h-3.5z"],
    prev:  ["M6 6h2.4v12H6z", "M20 6v12l-9.5-6z"],
    next:  ["M15.6 6H18v12h-2.4z", "M4 6v12l9.5-6z"],
    search: ["M10 3a7 7 0 015.29 11.6l4.55 4.55-1.41 1.41-4.55-4.55"
             + "A7 7 0 1110 3zm0 2a5 5 0 100 10 5 5 0 000-10z"],
    // Lines with a note of what comes after: Coming up.
    queue: ["M4 5h12v2H4z", "M4 10h12v2H4z", "M4 15h7v2H4z", "M15 13l6 3.5-6 3.5z"],
    // A speech bubble with lines: lyrics.
    lyrics: ["M4 4h16a2 2 0 012 2v10a2 2 0 01-2 2H9l-5 4v-4a2 2 0 01-2-2V6"
             + "a2 2 0 012-2zm3 4v2h10V8H7zm0 4v2h7v-2H7z"]
  };
  // Stroke-style icons (outlined arrows read better than filled
  // blobs for shuffle/repeat). fill:none, stroke:currentColor.
  var ICO_S = {
    shuffle: ["M3 7h4c1.5 0 2.4.8 3.3 2.1l3.4 5.8c.9 1.3 1.8 2.1 3.3 2.1H21",
              "M3 17h4c1.5 0 2.4-.8 3.3-2.1l3.4-5.8C14.6 7.8 15.5 7 17 7H21",
              "M18 4l3 3-3 3", "M18 14l3 3-3 3"],
    repeat: ["M7 7h10a4 4 0 014 4v1", "M17 3l4 4-4 4",
             "M17 17H7a4 4 0 01-4-4v-1", "M7 21l-4-4 4-4"],
    repeat1: ["M7 7h10a4 4 0 014 4v1", "M17 3l4 4-4 4",
              "M17 17H7a4 4 0 01-4-4v-1", "M7 21l-4-4 4-4",
              "M11 10.5l1.6-1V15"],
    // The lying eight: the music keeps playing after the queue.
    keep: ["M7 8.5C5 8.5 3.5 10.1 3.5 12s1.5 3.5 3.5 3.5c3.5 0 6.5-7 10-7"
           + " 2 0 3.5 1.6 3.5 3.5s-1.5 3.5-3.5 3.5c-3.5 0-6.5-7-10-7z"],
    // Liked: a plus to like the song, a tick while it is liked; a heart
    // for the place the liked things are kept (as on the phone).
    plus: ["M12 5v14", "M5 12h14"],
    check: ["M5 12.5l4.5 4.5L19 7.5"],
    heart: ["M12 20.5C7 16.3 3.5 13.1 3.5 9.2 3.5 6.6 5.5 4.6 8 4.6c1.6 0 3 .8 4 2.1 1-1.3 2.4-2.1 4-2.1"
            + " 2.5 0 4.5 2 4.5 4.6 0 3.9-3.5 7.1-8.5 11.3z"]
  };
  function svgIcon(name) {
    var ns = "http://www.w3.org/2000/svg";
    var s = document.createElementNS(ns, "svg");
    s.setAttribute("viewBox", "0 0 24 24");
    s.setAttribute("class", "ico");
    var stroke = ICO_S[name];
    (stroke || ICO[name] || []).forEach(function (d) {
      var p = document.createElementNS(ns, "path");
      p.setAttribute("d", d);
      if (stroke) {
        p.setAttribute("fill", "none");
        p.setAttribute("stroke", "currentColor");
        p.setAttribute("stroke-width", "2");
        p.setAttribute("stroke-linecap", "round");
        p.setAttribute("stroke-linejoin", "round");
      } else {
        p.setAttribute("fill", "currentColor");
        p.setAttribute("fill-rule", "evenodd");
      }
      s.appendChild(p);
    });
    return s;
  }
  function setIco(elm, name) {
    elm.textContent = "";
    elm.appendChild(svgIcon(name));
  }
  function playButton() {
    var b = el("button", "btn f");
    b.appendChild(svgIcon("play"));
    b.appendChild(document.createTextNode(" Play"));
    return b;
  }
  function bclass(i) { return "b" + (i % 8); }
  // A cover no larger than the screen draws it (the server's ?size=,
  // 2026-12-12: every card took the original, up to a megabyte each, and
  // a list of some hundred albums took them all at once). Covers from
  // elsewhere are taken as they are.
  function sized(url, px) {
    var u = String(url || "");
    if (u.indexOf("/runtime/music_art/") !== 0 || u.indexOf("?") >= 0) return url;
    return u + "?size=" + px;
  }
  // `px`: 480 for a card (sharp on a 4K TV too). Fetched when it nears the
  // screen, not all at once.
  function artBox(posterUrl, idx, round, px) {
    var a = el("div", "art " + bclass(idx) + (round ? " round" : ""));
    if (posterUrl) {
      var img = new Image();
      img.loading = "lazy"; img.decoding = "async";
      img.src = sized(posterUrl, px || 480);
      img.onerror = function () { img.remove(); };
      a.appendChild(img);
    }
    return a;
  }
  function fmt(s) {
    s = Math.max(0, Math.floor(s || 0));
    var m = Math.floor(s / 60), x = s % 60;
    return m + ":" + (x < 10 ? "0" : "") + x;
  }
  async function jget(path) {
    var r = await fetch(API + path, { headers: { "Accept": "application/json" } });
    if (!r.ok) throw new Error(path + " -> " + r.status);
    return r.json();
  }
  async function jpost(path, body) {
    var r = await fetch(API + path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: body ? JSON.stringify(body) : "{}"
    });
    return r.ok ? r.json() : null;
  }
  async function jdel(path) {
    var r = await fetch(API + path, { method: "DELETE" });
    return r.ok ? (r.json().catch(function () { return {}; })) : null;
  }
  async function jput(path, body) {
    var r = await fetch(API + path, {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {})
    });
    return r.ok ? r.json() : null;
  }
  // Where the page is, for the header: the way in that is open is lit
  // (the page had a line of crumbs under its name; 2026-12-12).
  function setCrumbs(html) {
    document.getElementById("crumbs").innerHTML = html;
    var text = String(html).replace(/<[^>]+>/g, "");
    var here = text === "Home" ? "home" : /^Home › Podcasts/.test(text) ? "podcasts" : /Artists/.test(text) ? "artists"
      : /Albums/.test(text) ? "albums" : /Playlists/.test(text) ? "playlists" : "";
    Array.prototype.forEach.call(document.querySelectorAll("#hdr-nav .hn"), function (e) {
      e.classList.toggle("here", e.dataset.k === here);
    });
  }

  // ---- focus / d-pad --------------------------------------------------
  function collectFocus() {
    // The now-playing bar is DISPLAY-ONLY — transport is the
    // remote's Play/Pause + ⏪/⏩ buttons (wired server-side, like
    // PPV). d-pad only browses the library.
    var modal = document.getElementById("modal");
    var root = (modal && modal.classList.contains("on"))
      ? document.getElementById("modal-sheet")
      : document.querySelector(".screen.on");
    focusables = root ? Array.prototype.slice.call(root.querySelectorAll(".f")) : [];
    // Header search is a GLOBAL focusable (reachable from any screen,
    // sits at row -1 so "up" from the top content row lands on it).
    // Excluded while a modal/OSK is open.
    // The whole now-playing bar (shuffle · prev · play/pause · next ·
    // repeat) is d-pad reachable: it's a global focus row that
    // tagBarFocus places just below the screen's content. (Remote
    // media keys still work too — this is additive.)
    if (!(modal && modal.classList.contains("on"))) {
      Array.prototype.forEach.call(document.querySelectorAll("#hdr-nav .hn"), function (e) {
        focusables.push(e);
      });
      var hs = document.getElementById("hdr-search");
      if (hs) focusables.push(hs);
      var hp = document.getElementById("hdr-person");
      if (hp && hp.style.display !== "none") focusables.push(hp);
      // The bar is there only while a song is, and not on On air (which
      // has its own keys): its keys can be reached only when it shows.
      if (barShown()) {
        var bar = document.querySelectorAll("#bar .fb");
        Array.prototype.forEach.call(bar, function (e) {
          focusables.push(e);
        });
      }
    }
    if (fi >= focusables.length) fi = focusables.length - 1;
    if (fi < 0) fi = 0;
    paintFocus();
  }
  function paintFocus() {
    focusables.forEach(function (e, i) {
      e.classList.toggle("focus", i === fi);
    });
    var cur = focusables[fi];
    // Home's backdrop takes the colour of the cover in focus.
    if (cur && cur._art && document.getElementById("s-home").classList.contains("on")) {
      paintBackdrop({ art: cur._art });
    }
    if (cur) reveal(cur);
  }
  // What is in focus, on screen: along its row first (a row runs past the
  // screen's edge), then the page up or down so the whole row shows with
  // its heading; the first row brings the page's top back with it.
  function reveal(cur) {
    var main = cur.closest ? cur.closest("main") : null;
    // A sheet over the page (the playlists to add to) scrolls by itself.
    if (!main) { if (cur.scrollIntoView && cur.closest(".sheet")) cur.scrollIntoView({ block: "nearest" }); return; }
    var track = cur.closest(".rail-track");
    if (track) {
      var tb = track.getBoundingClientRect(), cb = cur.getBoundingClientRect();
      var edge = tb.width * 0.035;
      if (cb.left < tb.left + edge) track.scrollLeft += cb.left - (tb.left + edge);
      else if (cb.right > tb.right - edge) track.scrollLeft += cb.right - (tb.right - edge);
    }
    var rows = focusables.filter(function (e) { return e.closest("main"); })
      .map(function (e) { return +e.dataset.r; }).filter(function (r) { return !isNaN(r); });
    if (rows.length && +cur.dataset.r === Math.min.apply(null, rows)) { main.scrollTop = 0; return; }
    var box = cur.closest(".rail") || cur.closest(".trkwrap") || cur;
    var mb = main.getBoundingClientRect(), bb = box.getBoundingClientRect();
    var gap = mb.height * 0.03;
    if (bb.top < mb.top + gap) main.scrollTop += bb.top - (mb.top + gap);
    else if (bb.bottom > mb.bottom - gap) main.scrollTop += bb.bottom - (mb.bottom - gap);
  }
  function move(dx, dy) {
    if (!focusables.length) return;
    var cur = focusables[fi];
    var cr = +cur.dataset.r;
    var cb = cur.getBoundingClientRect();
    var cx = cb.left + cb.width / 2;
    var best = -1, bestScore = 1e15;
    if (dy) {
      // Step to the NEAREST row in the dy direction, then pick the
      // key/card physically closest in x — so "up" from a key lands
      // on the one visually above it, regardless of how many keys
      // each row has (fixes the staggered-keyboard nav).
      var targetRow = null;
      focusables.forEach(function (e) {
        var r = +e.dataset.r;
        if (dy > 0 && r > cr && (targetRow === null || r < targetRow)) targetRow = r;
        if (dy < 0 && r < cr && (targetRow === null || r > targetRow)) targetRow = r;
      });
      if (targetRow === null) return;
      // Into a row of covers from something that isn't one (the buttons
      // above it, the header): its first cover on screen, not whichever
      // sits under the button.
      var fromRail = !!(cur.closest && cur.closest(".rail-track"));
      focusables.forEach(function (e, i) {
        if (+e.dataset.r !== targetRow) return;
        var b = e.getBoundingClientRect();
        var score = Math.abs(b.left + b.width / 2 - cx);
        // Up into the header: the way in that is lit (Home on Home), from
        // where right runs through the rest to Search; not whichever sits
        // above the button left.
        if (targetRow === -1 && cr >= 0) {
          var lit = document.querySelector("#hdr-nav .hn.here") || document.querySelector("#hdr-nav .hn");
          score = e === lit ? 0 : 1e9 + i;
        }
        var track = e.closest && e.closest(".rail-track");
        if (track && !fromRail) {
          var tb = track.getBoundingClientRect();
          score = b.left >= tb.left - 2 ? b.left - tb.left : 1e9 + i;
        }
        if (score < bestScore) { bestScore = score; best = i; }
      });
    } else {
      // Same row, nearest neighbour in the dx direction by x.
      focusables.forEach(function (e, i) {
        if (i === fi || +e.dataset.r !== cr) return;
        var b = e.getBoundingClientRect();
        var ex = b.left + b.width / 2;
        if (dx > 0 && ex <= cx) return;
        if (dx < 0 && ex >= cx) return;
        var score = Math.abs(ex - cx);
        if (score < bestScore) { bestScore = score; best = i; }
      });
    }
    if (best >= 0) { fi = best; paintFocus(); }
  }
  function activate() {
    var e = focusables[fi];
    if (e && e._action) e._action();
  }
  function goBack() {
    var modal = document.getElementById("modal");
    if (modal && modal.classList.contains("on")) { closeModal(); return; }
    if (nav.length > 1) { nav.pop(); nav[nav.length - 1](); }
  }
  // ---- modal layer (add-to-playlist picker / on-screen keyboard) ----
  function openModal(buildFn) {
    var sheet = document.getElementById("modal-sheet");
    sheet.innerHTML = "";
    buildFn(sheet);
    document.getElementById("modal").classList.add("on");
    fi = 0; collectFocus();
  }
  function closeModal() {
    if (osk) { osk.close(); osk = null; }
    document.getElementById("modal").classList.remove("on");
    var sh = document.getElementById("modal-sheet");
    sh.innerHTML = "";
    sh.classList.remove("osk-sheet");
    fi = 0; collectFocus();
  }
  function toast(msg) {
    var t = el("div", null, msg);
    t.style.cssText = "position:absolute;left:50%;bottom:" + (barShown() ? "calc(var(--bar) + 2.8vh)" : "4vh") + ";"
      + "transform:translateX(-50%);background:var(--accent);color:var(--accent-fg);"
      + "font-weight:700;padding:1.3vh 2.6vh;border-radius:92.5vh;font-size:2.1vh;z-index:60;white-space:nowrap";
    document.getElementById("stage").appendChild(t);
    setTimeout(function () { t.remove(); }, 2200);
  }
  // The Krevon keyboard (one row of keys, as on every TV). cb(text) on
  // Done; Back cancels. Search has Done too (its results are a page), so
  // the phone's typing box offers Done there as well.
  var osk = null;
  function oskPrompt(title, initial, cb, search) {
    openModal(function (sheet) {
      sheet.classList.add("osk-sheet");
      sheet.appendChild(el("h2", null, title));
      var field = el("div", null, "");
      var row = el("div", null, "");
      sheet.appendChild(field);
      sheet.appendChild(row);
      osk = window.KrevonKeyboard.create({
        field: field, row: row, kind: "name", capitals: !search, prompt: title,
        text: initial || "",
        onDone: function (text) {
          var v = text.trim();
          if (v) { closeModal(); cb(v); }
        }
      });
    });
  }
  document.addEventListener("keydown", function (ev) {
    if (osk) {
      // The keyboard's: ◀ ▶ OK, typing, Backspace; Back cancels.
      if (ev.key === "Escape") closeModal();
      else osk.key(ev);
      ev.preventDefault();
      return;
    }
    // A key wakes On air from its resting look, and that is all it does.
    lastKey = Date.now();
    if (document.getElementById("stage").classList.contains("ambient")) {
      setAmbient(false);
      ev.preventDefault();
      return;
    }
    // On the progress bar, left and right run through the song.
    var cur = focusables[fi];
    if (cur && cur.id === "npx-scrub" && (ev.key === "ArrowLeft" || ev.key === "ArrowRight")) {
      scrubBy(ev.key === "ArrowRight" ? 1 : -1);
      ev.preventDefault();
      return;
    }
    switch (ev.key) {
      case "ArrowUp": move(0, -1); ev.preventDefault(); break;
      case "ArrowDown": move(0, 1); ev.preventDefault(); break;
      case "ArrowLeft": move(-1, 0); ev.preventDefault(); break;
      case "ArrowRight": move(1, 0); ev.preventDefault(); break;
      case "Enter": activate(); ev.preventDefault(); break;
      case "Backspace": case "Escape": goBack(); ev.preventDefault(); break;
    }
  });

  // ---- screen plumbing ------------------------------------------------
  function showScreen(id) {
    ["s-home", "s-list", "s-detail", "s-np"].forEach(function (s) {
      var scr = document.getElementById(s);
      scr.classList.toggle("on", s === id);
      // A screen left is emptied (it is drawn again when it is come back
      // to), its covers still on their way let go: a long list's covers
      // went on arriving after it was left and held up the next page.
      if (s !== id && scr.firstChild) {
        Array.prototype.forEach.call(scr.querySelectorAll("img"), function (img) { img.removeAttribute("src"); });
        scr.innerHTML = "";
      }
    });
    var stage = document.getElementById("stage");
    // On air's backdrop (the cover, blurred) fills the whole screen; Home
    // and the detail pages take the colour of their cover.
    stage.classList.toggle("np-on", id === "s-np");
    stage.classList.toggle("home-on", id === "s-home");
    stage.classList.toggle("detail-on", id === "s-detail");
    if (id !== "s-np") setAmbient(false);
    document.getElementById("main").scrollTop = 0;
    if (id === "s-np") {
      var cur = queue[npPos];
      if (window.KrevonOnAir) window.KrevonOnAir.forget();   // painted again, not skipped as the same
      paintBackdrop(cur);
    } else if (id === "s-list") {
      paintBackdrop(null);
    }
  }
  // The player bar along the bottom: only while there is a song to show,
  // and not on On air, which is the song.
  function barShown() {
    var stage = document.getElementById("stage");
    return stage.classList.contains("has-np") && !stage.classList.contains("np-on");
  }
  function syncBar() {
    var stage = document.getElementById("stage");
    var has = queue.length > 0 && npPos >= 0;
    if (stage.classList.contains("has-np") === has) return;
    stage.classList.toggle("has-np", has);
    // Its keys join or leave the ones the arrows reach; the focus stays put.
    var cur = focusables[fi];
    collectFocus();
    var at = focusables.indexOf(cur);
    if (at >= 0 && at !== fi) { fi = at; paintFocus(); }
  }
  function rowsFromGrid(container, cols, startRow) {
    // assign data-r/data-c to .f children for 2D nav
    var items = container.querySelectorAll(".f");
    items.forEach(function (e, i) {
      e.dataset.r = startRow + Math.floor(i / cols);
      e.dataset.c = i % cols;
    });
    return startRow + Math.ceil(items.length / cols);
  }
  function tagBarFocus(baseRow) {
    var b = document.querySelectorAll("#bar .fb");
    b.forEach(function (e, i) { e.dataset.r = baseRow; e.dataset.c = i; });
  }

  // ---- LIKED (2026-12-17) ---------------------------------------------
  // What this person likes is the server's (/library/music/liked): songs,
  // artists, albums and playlists, for every screen of theirs. Kept here
  // as keys so a key can say whether its song, artist, album or playlist
  // is liked. A mark shows at once and is taken back if the server does
  // not keep it; on a server that keeps no Liked nothing is offered.
  var likedKeys = null, likedData = null;
  function likedFold(x) {
    var t = String(x == null ? "" : x);
    try { t = t.normalize("NFKD").replace(/[\u0300-\u036f]/g, ""); } catch (e) {}
    return t.toLowerCase();
  }
  function likedKey(kind, about) {
    about = about || {};
    if (kind === "song") return "song:" + about.entry_id;
    if (kind === "artist") return "artist:" + likedFold(about.artist);
    if (kind === "album") return "album:" + likedFold(about.artist) + "\u001f" + likedFold(about.album);
    if (kind === "playlist") return "playlist:" + about.playlist_id;
    return "";
  }
  function likedReady() { return likedKeys !== null; }
  function likedHas(kind, about) { return !!(likedKeys && likedKeys[likedKey(kind, about)]); }
  // Everything liked, read from the server: resolves to it, or null.
  async function likedLoad() {
    var d = null;
    try { d = await jget("/library/music/liked"); } catch (e) { d = null; }
    if (!d || !d.songs) return null;
    var keys = {};
    (d.songs || []).forEach(function (t) { keys[likedKey("song", { entry_id: t.entry_id })] = true; });
    (d.artists || []).forEach(function (a) { keys[likedKey("artist", { artist: a.artist })] = true; });
    (d.albums || []).forEach(function (a) { keys[likedKey("album", { artist: a.artist, album: a.album_raw })] = true; });
    (d.playlists || []).forEach(function (p) { keys[likedKey("playlist", { playlist_id: p.id })] = true; });
    likedKeys = keys; likedData = d;
    paintLike();
    return d;
  }
  // Like this, or no longer; says so. Resolves to whether the server kept it.
  async function likedSet(kind, about, on, name) {
    if (!likedKeys) return false;
    var key = likedKey(kind, about), body = { kind: kind, on: !!on };
    Object.keys(about).forEach(function (k) { body[k] = about[k]; });
    if (on) likedKeys[key] = true; else delete likedKeys[key];
    paintLike();
    var res = null;
    try { res = await jpost("/library/music/liked", body); } catch (e) { res = null; }
    var ok = !!(res && res.ok);
    if (!ok) { if (on) delete likedKeys[key]; else likedKeys[key] = true; paintLike(); }
    toast(ok ? (on ? "Added to Liked" : "Removed from Liked") + (name ? ": " + name : "") : "Couldn't change that");
    return ok;
  }
  // On air's like key: a plus, or a tick and lit while the song is liked;
  // out of the arrows' way when the song can't be liked.
  function paintLike() {
    var e = document.getElementById("npx-like");
    if (!e) return;
    var t = queue[npPos];
    var can = likedReady() && !!t && t.entry_id != null;
    var on = can && likedHas("song", { entry_id: t.entry_id });
    setIco(e, on ? "check" : "plus");
    e.classList.toggle("on", on);
    e.classList.toggle("off", !can);
  }
  function toggleLike() {
    var t = queue[npPos];
    if (!t) { toast("Nothing is playing"); return; }
    if (!likedReady() || t.entry_id == null) { toast("This song can't be liked here"); return; }
    likedSet("song", { entry_id: t.entry_id }, !likedHas("song", { entry_id: t.entry_id }), t.title);
  }
  // The Like key of an artist's, an album's or a playlist's page ("＋ Like",
  // "✓ Liked"); null on a server that keeps no Liked.
  function likeButton(kind, about, name) {
    if (!likedReady()) return null;
    var b = el("button", "btn sec f", likedHas(kind, about) ? "✓ Liked" : "＋ Like");
    b._action = async function () {
      await likedSet(kind, about, !likedHas(kind, about), name);
      b.textContent = likedHas(kind, about) ? "✓ Liked" : "＋ Like";
    };
    return b;
  }

  // ---- HOME -----------------------------------------------------------
  // 2026-12-12: the hub, as TV Shows has one. What was playing across the
  // top with its cover behind it, then rows a remote runs along: what was
  // played lately, today's Krevon mixes, radio like the artists played,
  // what was just added, the songs played most, the artists, the
  // playlists, a mix for each decade and each kind of music, the newest
  // releases. The page's backdrop takes the colour of the cover in focus.
  // (It was Good morning, a small card, two rows and three text tiles.)
  var COLS = 7;                       // covers across a grid
  var ROW_MOST = 14;                  // cards in a row before its "All …" card
  function cssUrl(u) { return "url(\"" + String(u).replace(/"/g, "%22") + "\")"; }
  function card(art, title, meta, round, action, idx) {
    var c = el("div", "card f" + (round ? " rnd" : ""));
    c.appendChild(artBox(art, idx || 0, round));
    c.appendChild(el("div", "ttl", title));
    if (meta) c.appendChild(el("div", "meta", meta));
    c._art = art; c._action = action;
    return c;
  }
  // A card that leads on (All mixes, All artists, New playlist): a sign
  // on Krevon blue where a cover would be.
  function signCard(sign, title, meta, action) {
    var c = el("div", "card f");
    var box = artBox(null, 2, false);
    box.classList.add("sign");
    // "heart": drawn (a heart from the TV's fonts comes out as a red picture).
    if (sign === "heart") box.appendChild(svgIcon("heart")); else box.textContent = sign;
    c.appendChild(box);
    c.appendChild(el("div", "ttl", title));
    if (meta) c.appendChild(el("div", "meta", meta));
    c._action = action;
    return c;
  }
  // A row of cards under a heading: one row for the arrows (r).
  function rail(parent, title, cards, r) {
    if (!cards.length) return r;
    var box = el("div", "rail");
    box.appendChild(el("div", "rail-h", title));
    var track = el("div", "rail-track");
    cards.forEach(function (c, i) { c.dataset.r = r; c.dataset.c = i; track.appendChild(c); });
    box.appendChild(track);
    parent.appendChild(box);
    return r + 1;
  }
  function plural(n, one, many) { return n + " " + (n === 1 ? one : many); }
  // "Album · Bad Religion" for an album played lately; its kind otherwise.
  function recentMeta(x) {
    if (x.kind !== "album") return kindName(x.kind);
    var artist = String(x.ref || "").split("\u001f")[0];
    return artist ? "Album · " + artist : "Album";
  }
  async function renderHome() {
    showScreen("s-home");
    setCrumbs("Home");
    var s = document.getElementById("s-home");
    if (!s.firstChild) s.appendChild(el("div", "loading", "Loading…"));
    var get = function (path, otherwise) { return jget(path).catch(function () { return otherwise; }); };
    var res = await Promise.all([
      get("/library/music/artists?limit=80", null), get("/library/music/albums?limit=" + ROW_MOST + "&sort=newest", null),
      get("/library/music/playlists", { playlists: [] }), get("/library/music/recent", { recent: [] }),
      get("/library/music/mixes", { mixes: [] }), get("/library/music/mixes/new-arrivals?limit=80", null),
      get("/library/music/history?limit=1", null), likedLoad(), get(POD, null)]);
    var mixes = (res[4] && res[4].mixes) || [];
    var most = mixes.some(function (m) { return m.id === "most-played"; })
      ? await get("/library/music/mixes/most-played", null) : null;
    // Another screen was opened while the library answered.
    if (!s.classList.contains("on")) return;
    var artists = (res[0] && res[0].artists) || [], nArtists = (res[0] && res[0].total) || 0;
    var newest = (res[1] && res[1].albums) || [], nAlbums = (res[1] && res[1].total) || 0;
    var lists = (res[2] && res[2].playlists) || [];
    var recent = ((res[3] && res[3].recent) || []).slice(0, ROW_MOST + 1);
    var arrivals = (res[5] && res[5].tracks) || [];
    s.innerHTML = "";
    var r = 0;
    var h = new Date().getHours();
    var greet = h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
    if (!res[0] && !res[1]) {
      s.appendChild(el("h1", null, greet));
      s.appendChild(el("div", "loading", "The music library didn't answer. Press Back and open Music again."));
    } else if (!nArtists && !nAlbums) {
      // A new install has no music yet (this channel exists from the first
      // start): say what to do instead of empty rows.
      s.appendChild(el("h1", null, greet));
      s.appendChild(el("div", "loading",
        "No music in the library yet. On the server's web page, open " +
        "Library Admin and add your music folder — it shows up here " +
        "after the next library scan."));
    }
    if (recent.length) {
      // Pick up where you left off: the last thing played, to play again.
      var it = recent[0];
      var hero = el("div", "hero");
      var bd = el("div", "hero-bd");
      if (it.art) bd.style.backgroundImage = cssUrl(sized(it.art, 320));
      hero.appendChild(bd); hero.appendChild(el("div", "hero-scrim"));
      var hin = el("div", "hero-in");
      var hc = artBox(it.art, 0, it.kind === "artist", 800); hc.classList.add("hc");
      var hw = el("div", "hw");
      hw.appendChild(el("div", "hl", greet + " · Pick up where you left off"));
      hw.appendChild(el("div", "ht", it.title));
      hw.appendChild(el("div", "hm", recentMeta(it)));
      var hb = el("div", "btnrow");
      var pb = playButton(); pb._action = function () { playItem(it, false); };
      var sb = el("button", "btn sec f", "Shuffle"); sb._action = function () { playItem(it, true); };
      var keys = [pb, sb];
      // A mix is its songs: there is no page of it to open.
      if (it.kind !== "mix") {
        var ob = el("button", "btn sec f", "Open"); ob._action = function () { openItem(it); };
        keys.push(ob);
      }
      keys.forEach(function (e, i) { e.dataset.r = r; e.dataset.c = i; e._art = it.art; hb.appendChild(e); });
      hw.appendChild(hb);
      hin.appendChild(hc); hin.appendChild(hw);
      hero.appendChild(hin);
      s.appendChild(hero);
      r += 1;
      r = rail(s, "Recently played", recent.slice(1).map(function (x, i) {
        return card(x.art, x.title, recentMeta(x), x.kind === "artist", function () { openItem(x); }, i);
      }), r);
    } else if (nArtists || nAlbums) {
      s.appendChild(el("h1", null, greet));
    }
    if (mixes.length) {
      // Today's (New arrivals, the person's most played, and those chosen
      // for them each day), and every mix a card away.
      var todays = mixes.filter(function (m) { return m.featured; });
      var cards = (todays.length ? todays : mixes).slice(0, 6).map(mixCard);
      cards.push(signCard("≡", "All mixes", plural(mixes.length, "Krevon mix", "Krevon mixes"),
        function () { openMixes(mixes); }));
      r = rail(s, "Krevon mixes", cards, r);
    }
    // Radio like the artists played lately: songs like theirs, from the
    // whole library (the server's radio).
    var posters = {};
    artists.forEach(function (a) { posters[String(a.artist || a.artist_key).toLowerCase()] = a.poster_url; });
    var played = [];
    recent.forEach(function (x) {
      var name = x.kind === "artist" ? x.ref : x.kind === "album" ? String(x.ref || "").split("\u001f")[0] : "";
      if (name && played.indexOf(name) < 0) played.push(name);
    });
    r = rail(s, "Krevon radio", played.slice(0, 8).map(function (name, i) {
      return card(posters[name.toLowerCase()] || null, name, "Songs like theirs", true,
        function () { startRadio("artist", name); }, i);
    }), r);
    // Just added: the albums of what came in lately.
    var seen = {}, added = [];
    arrivals.forEach(function (t) {
      var key = (t.artist || "") + "\u001f" + (t.album || "");
      if (!t.album || !t.artist || seen[key]) return;
      seen[key] = true; added.push(t);
    });
    r = rail(s, "Just added", added.slice(0, ROW_MOST).map(function (t, i) {
      return card(t.art, t.album, t.artist, false, function () { openArtist(t.artist, t.album); }, i);
    }), r);
    // The songs this person played most this month: OK plays from there.
    var mostTracks = ((most && most.tracks) || []).map(listTrack);
    var mc = mostTracks.slice(0, ROW_MOST).map(function (t, i) {
      return card(t.art, t.title, t.artist, false, function () {
        play(mostTracks, i, true);
        recordRecent("mix", "most-played", "Your most played", mostTracks[0] && mostTracks[0].art);
      }, i);
    });
    // Everything kept of what they heard, a card away: to see it and to
    // take out what shouldn't count (2026-12-14).
    var heard = (res[6] && res[6].total) || 0, nevers = (res[6] && res[6].never) || 0;
    var hc = (heard || nevers)
      ? signCard("≡", "Listening history", plural(heard, "song", "songs"), function () { openHistory(); }) : null;
    if (hc && mostTracks.length) mc.push(hc);
    r = rail(s, "Your most played", mc, r);
    // Nothing played often enough yet: the history under its own heading.
    if (hc && !mostTracks.length) r = rail(s, "Your listening", [hc], r);
    // Liked: everything this person marked, a card away, then the
    // playlists, albums and artists among it (the newest first of each).
    var lk = res[7];
    if (lk && (lk.songs.length || (lk.playlists || []).length || (lk.albums || []).length || (lk.artists || []).length)) {
      // A card's line is one short line: the songs, and how many more.
      var more = (lk.playlists || []).length + (lk.albums || []).length + (lk.artists || []).length;
      var lline = lk.songs.length ? plural(lk.songs.length, "song", "songs") + (more ? " + " + more + " more" : "") : more + " liked";
      var lc = [signCard("heart", "Liked", lline, function () { openLiked(); })];
      (lk.playlists || []).forEach(function (p, i) {
        lc.push(card(p.poster_url, p.name, plural(p.track_count || 0, "song", "songs"), false,
          function () { openPlaylist(p.id); }, i));
      });
      (lk.albums || []).forEach(function (a, i) {
        lc.push(card(a.poster_url, a.album || "Unknown", (a.artist || "") + (a.year ? " · " + a.year : ""), false,
          function () { openArtist(a.artist, a.album_raw || a.album); }, i));
      });
      (lk.artists || []).forEach(function (a, i) {
        lc.push(card(a.poster_url, a.artist, plural(a.album_count || 0, "album", "albums"), true,
          function () { openArtist(a.artist); }, i));
      });
      r = rail(s, "Liked", lc.slice(0, ROW_MOST + 1), r);
    }
    if (artists.length) {
      // Those of what was played lately first, then the library's.
      var lower = played.map(function (n) { return n.toLowerCase(); });
      var first = [], rest = [];
      artists.forEach(function (a) {
        (lower.indexOf(String(a.artist || a.artist_key).toLowerCase()) >= 0 ? first : rest).push(a);
      });
      var ac = first.concat(rest).slice(0, ROW_MOST).map(function (a, i) {
        return card(a.poster_url, a.artist || a.artist_key || "Unknown", plural(a.album_count || 0, "album", "albums"), true,
          function () { openArtist(a.artist || a.artist_key); }, i);
      });
      ac.push(signCard("≡", "All artists", plural(nArtists, "artist", "artists"), function () { openArtists(); }));
      r = rail(s, "Artists", ac, r);
    }
    // Podcasts: the shows this person follows (an older server has none).
    var pods = (res[8] && res[8].shows) || [];
    if (pods.length) {
      var podc = pods.slice(0, ROW_MOST).map(function (sh, i) {
        return card(sh.art, sh.title, sh.unplayed ? sh.unplayed + " to play" : "All played", false,
          function () { openPodcast(sh.id); }, i);
      });
      podc.push(signCard("≡", "Podcasts", plural(pods.length, "show", "shows"), function () { openPodcasts(); }));
      r = rail(s, "Your podcasts", podc, r);
    }
    if (lists.length) {
      var pc = lists.slice(0, ROW_MOST).map(function (p, i) {
        return card(p.poster_url, p.name, plural(p.track_count || 0, "song", "songs"), false,
          function () { openPlaylist(p.id); }, i);
      });
      pc.push(signCard("≡", "All playlists", plural(lists.length, "playlist", "playlists"), function () { openPlaylists(); }));
      r = rail(s, "Your playlists", pc, r);
    }
    // A mix for each decade (the newest first) and each kind of music (the
    // ones with the most songs first).
    var decades = mixes.filter(function (m) { return /^decade-/.test(m.id); })
      .sort(function (a, b) { return a.id < b.id ? 1 : -1; });
    r = rail(s, "Decades", decades.map(mixCard), r);
    var kinds = mixes.filter(function (m) { return /^genre-/.test(m.id); })
      .sort(function (a, b) { return (b.track_count || 0) - (a.track_count || 0); });
    r = rail(s, "Kinds of music", kinds.map(mixCard), r);
    if (newest.length) {
      var nc = newest.map(function (a, i) {
        return card(a.poster_url, a.album || "Unknown", (a.artist || "") + (a.year ? " · " + a.year : ""), false,
          function () { openArtist(a.artist || a.artist_key, a.album_raw || a.album); }, i);
      });
      nc.push(signCard("≡", "All albums", plural(nAlbums, "album", "albums"), function () { openAlbums(); }));
      r = rail(s, "Newest releases", nc, r);
    }
    tagBarFocus(r);
    fi = 0; collectFocus();
  }
  function kindName(k) {
    return k === "artist" ? "Artist" : k === "album" ? "Album" : k === "mix" ? "Krevon mix" : "Playlist";
  }
  function openItem(it) {
    if (it.kind === "artist") openArtist(it.ref);
    else if (it.kind === "album") {
      var p = String(it.ref).split("\u001f");
      openArtist(p[0], p[1] || "");
    } else if (it.kind === "mix") playMix({ id: it.ref, name: it.title, arts: it.art ? [it.art] : [] });
    else openPlaylist(Number(it.ref));
  }
  // A Recently played item's songs, to play it straight from Home.
  async function itemTracks(it) {
    if (it.kind === "playlist") {
      var d = await jget("/library/music/playlists/" + Number(it.ref));
      return (d.tracks || []).map(listTrack);
    }
    if (it.kind === "mix") {
      var mx = await jget("/library/music/mixes/" + encodeURIComponent(it.ref));
      return (mx.tracks || []).map(listTrack);
    }
    var p = String(it.ref).split("\u001f");
    var a = await jget("/library/music/artists/" + encodeURIComponent(p[0]));
    var albums = (a.albums || []).filter(function (x) {
      return it.kind !== "album" || (x.album_raw || x.album) === p[1] || x.album === p[1];
    });
    var out = [];
    albums.forEach(function (al) {
      (al.tracks || []).forEach(function (t) { out.push(trackObj(t, a.artist, al.album, al.album_art_url)); });
    });
    return out;
  }
  async function playItem(it, shuffled) {
    var tracks = [];
    try { tracks = await itemTracks(it); } catch (e) {}
    if (!tracks.length) { toast("Nothing to play there"); return; }
    if (shuffled) tracks = shuffledCopy(tracks);
    play(tracks, 0, it.kind !== "album");
    if (it.kind !== "album") recordRecent(it.kind, it.ref, it.title, it.art);
  }
  async function playMix(m) {
    var d;
    try { d = await jget("/library/music/mixes/" + encodeURIComponent(m.id)); } catch (e) {}
    var tracks = ((d && d.tracks) || []).map(listTrack);
    if (!tracks.length) { toast("That mix is empty"); return; }
    play(tracks, 0, true);
    // The mix itself in Recently played, not its first song's album.
    recordRecent("mix", m.id, m.name, (m.arts && m.arts[0]) || (tracks[0] && tracks[0].art));
  }
  // A song of a playlist or a mix, as the queue holds it.
  function listTrack(t) {
    return { path: t.path || t.realpath, title: t.track_title || t.title || "Untitled", artist: t.artist,
             album: t.album, art: t.art, entry_id: t.entry_id, duration: t.duration };
  }
  function shuffledCopy(a) {
    var b = a.slice();
    for (var i = b.length - 1; i > 0; i--) { var j = Math.floor(Math.random() * (i + 1)); var t = b[i]; b[i] = b[j]; b[j] = t; }
    return b;
  }

  // ---- ON AIR (Now Playing: full-art view; same controls as the bar) --
  // 2026-12-10: the music channel's resting screen. A big cover with its
  // title, artist and album beside it, the cover's colour behind (blurred,
  // under Krevon's navy), and Coming up: the next songs in play order.
  function openNowPlaying() {
    showScreen("s-np");
    setCrumbs("On air");
    var s = document.getElementById("s-np");
    s.innerHTML = "";
    var art = el("div"); art.id = "npx-art";
    var meta = el("div"); meta.id = "npx-meta";
    var onair = el("div", "onair"); onair.appendChild(document.createElement("i"));
    onair.appendChild(document.createTextNode("ON AIR"));
    var t = el("div"); t.id = "npx-t";
    var a = el("div"); a.id = "npx-a";
    var al = el("div"); al.id = "npx-al";
    // The progress bar can be reached (up from the keys): on it, left and
    // right run through the song (2026-12-12; a song could not be moved in).
    var scrub = el("div", "f"); scrub.id = "npx-scrub";
    scrub.dataset.r = 0; scrub.dataset.c = 0;
    scrub._action = togglePause;
    var cur = el("span", null, "0:00"); cur.id = "npx-cur";
    var bar = el("div"); bar.id = "npx-bar";
    var fill = document.createElement("i"); fill.id = "npx-fill";
    bar.appendChild(fill);
    var dur = el("span", null, "0:00"); dur.id = "npx-dur";
    scrub.appendChild(cur); scrub.appendChild(bar); scrub.appendChild(dur);
    var ctrls = el("div"); ctrls.id = "npx-ctrls";
    function k(id, cls, action) {
      var e = el("div", "npx-k f" + (cls ? " " + cls : ""));
      if (id) e.id = id;
      e._action = action;
      return e;
    }
    var shuf = k("npx-shuf", null, toggleShuffle);
    var prev = k(null, null, musicPrev);
    var playb = k("npx-btn", "npx-play", togglePause);
    var next = k(null, null, musicNext);
    var rep = k("npx-rep", null, cycleRepeat);
    // Liked: the song playing kept as one this person likes (2026-12-17).
    var likeK = k("npx-like", null, toggleLike);
    var lyrK = k("npx-lyrk", null, toggleLyrics);
    // Keep playing on or off, for this TV (2026-12-11: it could only be
    // turned off by hand in the browser's storage).
    var keepK = k("npx-keep", null, toggleKeepPlaying);
    // Coming up, all of it: the songs still to play, to jump to one.
    var queK = k("npx-que", null, function () { openQueue(); });
    setIco(prev, "prev"); setIco(next, "next"); setIco(lyrK, "lyrics"); setIco(keepK, "keep"); setIco(queK, "queue");
    // Its sign from the start (the player's word, a second on, corrects
    // it): never an empty key.
    setIco(playb, npClock.paused ? "play" : "pause");
    var keysRow = likedReady() ? [shuf, prev, playb, next, rep, likeK, keepK, queK, lyrK]
                               : [shuf, prev, playb, next, rep, keepK, queK, lyrK];
    keysRow.forEach(function (e, i) {
      e.dataset.r = 1; e.dataset.c = i; ctrls.appendChild(e);
    });
    [onair, t, a, al, scrub, ctrls].forEach(function (e) { meta.appendChild(e); });
    // Lyrics (2026-12-09): the song's own, beside the cover when it has
    // them (krevon/music_lyrics.py); the cover and controls step aside.
    var main = el("div"); main.id = "npx-main";
    main.appendChild(art); main.appendChild(meta);
    var panel = el("div"); panel.id = "npx-lyr";
    var lines = el("div"); lines.id = "npx-lyr-lines";
    panel.appendChild(lines);
    var top = el("div"); top.id = "npx-top";
    top.appendChild(main); top.appendChild(panel);
    var nextBox = el("div"); nextBox.id = "npx-next";
    nextBox.appendChild(el("h3", null, "Coming up"));
    var strip = el("div", "strip"); strip.id = "npx-strip";
    nextBox.appendChild(strip);
    s.appendChild(top); s.appendChild(nextBox);
    comingKey = null;
    paintNowPlaying(); paintShuffle(); paintRepeat(); paintKeepPlaying(); paintComingUp();
    // What is liked may have changed on another screen of theirs.
    likedLoad();
    paintProgress();
    tagBarFocus(2);
    collectFocus();
    fi = Math.max(0, focusables.indexOf(playb)); paintFocus();  // default focus = play/pause
    lastKey = Date.now();
  }

  // ---- the song's place ------------------------------------------------
  // The player's time arrives once a second; between, it is counted on.
  function nowTime() {
    return npClock.paused ? npClock.time : npClock.time + (Date.now() - npClock.at) / 1000;
  }
  function paintProgress() {
    var t = Math.max(0, nowTime()), d = npClock.duration || 0;
    if (d) t = Math.min(t, d);
    var pct = d ? Math.max(0, Math.min(100, t / d * 100)) : 0;
    var setTxt = function (id, v) { var e = document.getElementById(id); if (e) e.textContent = v; };
    var setW = function (id) { var e = document.getElementById(id); if (e) e.style.width = pct + "%"; };
    setTxt("np-cur", fmt(t)); setTxt("np-dur", fmt(d));
    setTxt("npx-cur", fmt(t)); setTxt("npx-dur", fmt(d));
    setW("np-fill"); setW("npx-fill");
  }
  // Left or right on the progress bar: ten seconds, more for each press
  // that follows quickly (10, 10, 20, 20, 30…), to the song's start or
  // three seconds before its end.
  var scrubRun = { at: 0, n: 0, dir: 0 };
  function scrubBy(dir) {
    var d = npClock.duration || 0;
    if (!d) return;
    var now = Date.now();
    scrubRun.n = (now - scrubRun.at < 700 && scrubRun.dir === dir) ? scrubRun.n + 1 : 0;
    scrubRun.at = now; scrubRun.dir = dir;
    var step = Math.min(30, 10 * (1 + Math.floor(scrubRun.n / 2)));
    var to = Math.round(Math.max(0, Math.min(d - 3, nowTime() + dir * step)));
    npClock = { time: to, at: now, paused: npClock.paused, duration: d };
    seekHold = now;
    paintProgress(); tickLyrics(true);
    jpost("/player/music/seek/" + to);
  }
  // A status read just before a seek still has the place before it: for a
  // moment after one, the place asked for stands.
  var seekHold = 0;

  // ---- COMING UP, all of it (2026-12-12) --------------------------------
  // On air shows the next four. This is every song still to play, in the
  // order they will: OK on one plays from there.
  async function openQueue() {
    var order = null;
    try {
      var got = await jget("/player/music/upcoming?limit=300");
      if (got && Array.isArray(got.upcoming)) order = got.upcoming;
    } catch (e) {}
    // A player from before it: the queue's own order (shuffle off).
    if (!order) {
      order = [];
      if (!shufOn) for (var i = npPos + 1; i < queue.length; i++) order.push(i);
    }
    order = order.filter(function (i) { return i >= 0 && i < queue.length; });
    showScreen("s-list");
    setCrumbs("On air › <b>Coming up</b>");
    var s = document.getElementById("s-list"); s.innerHTML = "";
    s.appendChild(el("h1", null, "Coming up"));
    var cur = queue[npPos];
    if (cur) {
      s.appendChild(el("h2", null, "Playing now"));
      var nowRow = songRow(cur, 0, 0, function () { goBack(); });
      s.appendChild(nowRow);
    }
    s.appendChild(el("h2", null, order.length ? plural(order.length, "song", "songs") + " after it" : "Nothing after this song"));
    var tl = el("div", "tracks");
    order.forEach(function (qi, n) {
      tl.appendChild(songRow(queue[qi], n, 1 + n, async function () {
        var res = await jpost("/player/music/jump/" + qi);
        // A player from before it: the queue again, from that song.
        if (!res || !res.ok) { nav.pop(); await play(queue, qi, true); return; }
        npPos = qi; paintNowPlaying();
        goBack();
      }));
    });
    s.appendChild(tl);
    tagBarFocus(1 + order.length);
    fi = cur ? Math.min(2, Math.max(0, order.length ? 2 : 0)) : 0; collectFocus();
  }

  // ---- On air at rest (2026-12-12) ---------------------------------------
  // A song's cover and name stood still on a TV for as long as an album
  // played. After three minutes without a key, On air puts its keys, the
  // progress bar, Coming up and the header away and lets the cover and
  // the song's name drift slowly; the first key brings it all back (and
  // does nothing else).
  var lastKey = Date.now();
  var REST_AFTER = 180000;
  function setAmbient(on) {
    document.getElementById("stage").classList.toggle("ambient", !!on);
  }
  setInterval(function () {
    var np = document.getElementById("s-np");
    var modal = document.getElementById("modal");
    if (!np.classList.contains("on") || npClock.paused || modal.classList.contains("on")) return;
    if (Date.now() - lastKey > REST_AFTER) setAmbient(true);
  }, 5000);


  // Coming up: the next songs in the order they will play. The player says
  // which (`upcoming`, indices into the queue); a player from before it
  // does when shuffle is off by the queue's own order, and with shuffle on
  // the strip waits.
  var comingUp = null, comingKey = null;
  function paintComingUp() {
    var strip = document.getElementById("npx-strip");
    if (!strip) return;
    var idx = comingUp;
    if (!idx) {
      idx = [];
      if (!shufOn) for (var i = npPos + 1; i < queue.length && idx.length < 4; i++) idx.push(i);
    }
    idx = idx.filter(function (i) { return i >= 0 && i < queue.length; }).slice(0, 4);
    var key = idx.join(",") + "|" + queue.length;
    if (key === comingKey) return;
    comingKey = key;
    strip.innerHTML = "";
    document.getElementById("npx-next").classList.toggle("none", !idx.length);
    idx.forEach(function (qi, n) {
      var tr = queue[qi], card = el("div", "nx");
      var c = el("div", "c");
      if (tr.art) c.style.backgroundImage = cssUrl(sized(tr.art, 160));
      var w = el("div", "w");
      if (n === 0) w.appendChild(el("div", "n", "Next"));
      w.appendChild(el("div", "t", tr.title || "Untitled"));
      w.appendChild(el("div", "a", tr.artist || ""));
      card.appendChild(c); card.appendChild(w);
      strip.appendChild(card);
    });
  }

  // The cover's colour and the backdrop: onair.js (shared with radio.html).
  // A small copy: it is blurred, and its colour is read from 24 pixels.
  function paintBackdrop(t) {
    if (!window.KrevonOnAir) return;
    window.KrevonOnAir.paintBackdrop(t && t.art ? { art: sized(t.art, 320) } : t);
  }

  // ---- SEARCH ---------------------------------------------------------
  function openSearch() {
    oskPrompt("Search music", "", function (q) { runSearch(q); }, true);
  }
  function searchTrackObj(t) {
    return {
      path: t.path || t.realpath, title: t.track_title || "Untitled",
      artist: t.artist, album: t.album, art: t.album_art_url,
      entry_id: t.id != null ? t.id : t.entry_id,
      track_number: t.track_number, duration: t.duration
    };
  }
  async function runSearch(q) {
    listLoading();
    var data;
    try {
      data = await jget("/library/music/search?q=" +
        encodeURIComponent(q) + "&limit=40");
    } catch (e) { return errScreen("Search failed."); }
    setCrumbs("Home › <b>Search</b> · “" + esc(q) + "”");
    var s = document.getElementById("s-list"); s.innerHTML = "";
    s.appendChild(el("h1", null, "Results for “" + q + "”"));
    var artists = data.artists || [], albums = data.albums || [],
        tracks = data.tracks || [];
    var row = 0;
    if (q.trim().length >= 3) {
      var mr = el("div", "btnrow");
      var mb = mixButton(q.trim());
      mb.dataset.r = 0; mb.dataset.c = 0;
      mr.appendChild(mb); s.appendChild(mr);
      row = 1;
    }
    if (!artists.length && !albums.length && !tracks.length) {
      s.appendChild(el("div", "loading",
        "No matches for “" + q + "”. Press Back and try again."));
      tagBarFocus(row);
      fi = 0; collectFocus(); return;
    }
    if (artists.length) {
      s.appendChild(el("h2", null, "Artists"));
      var ga = el("div", "grid g-cards");
      artists.forEach(function (a, i) {
        ga.appendChild(card(a.poster_url, a.artist || a.artist_key || "Unknown",
          plural(a.album_count || 0, "album", "albums"), true,
          function () { openArtist(a.artist || a.artist_key); }, i));
      });
      s.appendChild(ga);
      row = rowsFromGrid(ga, COLS, row);
    }
    if (albums.length) {
      s.appendChild(el("h2", null, "Albums"));
      var gb = el("div", "grid g-cards");
      albums.forEach(function (a, i) {
        gb.appendChild(card(a.poster_url, a.album || "Unknown", a.artist || "", false,
          function () { openArtist(a.artist || a.artist_key, a.album_raw || a.album); }, i));
      });
      s.appendChild(gb);
      row = rowsFromGrid(gb, COLS, row);
    }
    if (tracks.length) {
      s.appendChild(el("h2", null, "Songs"));
      var plays = tracks.map(searchTrackObj);
      var tl = el("div", "tracks");
      plays.forEach(function (t, i) {
        var wrap = el("div", "trkwrap");
        var r = el("div", "trk f");
        r.appendChild(el("div", "n", String(t.track_number || (i + 1))));
        var mid = el("div", null, t.title);
        if (t.artist) {
          mid.appendChild(el("div", "meta",
            t.artist + (t.album ? " · " + t.album : "")));
        }
        r.appendChild(mid);
        r.appendChild(el("div", "d", t.duration ? fmt(t.duration) : ""));
        r._action = function () { play(plays, i); };
        var add = el("div", "rowbtn f", "＋");
        add._action = function () {
          if (t.entry_id != null) openAddPicker([t.entry_id], t.title);
        };
        r.dataset.r = row + i; r.dataset.c = 0;
        add.dataset.r = row + i; add.dataset.c = 1;
        wrap.appendChild(r); wrap.appendChild(add);
        tl.appendChild(wrap);
      });
      s.appendChild(tl);
      row += plays.length;
    }
    tagBarFocus(row);
    fi = 0; collectFocus();
  }

  // ---- LIST (artists / albums) ---------------------------------------
  var listTurn = 0;
  function listLoading() {
    showScreen("s-list");
    var s = document.getElementById("s-list");
    s.innerHTML = "<h1>Loading…</h1><div class='loading'>Fetching your library…</div>";
    listTurn += 1;
    return listTurn;
  }
  // A list whose answer came after another page was opened (Back pressed
  // twice quickly): it is not drawn over the page that is open now.
  function listLeft(turn) {
    return turn !== listTurn || !document.getElementById("s-list").classList.contains("on");
  }
  // A whole list, 500 at a time (2026-12-12: the page asked for the first
  // 120 and showed those: a library of 621 albums listed 120).
  async function fetchAll(path, key) {
    var out = [], total = null, sep = path.indexOf("?") < 0 ? "?" : "&";
    while (out.length < 20000 && (total === null || out.length < total)) {
      var d = await jget(path + sep + "limit=500&offset=" + out.length);
      var got = d[key] || [];
      if (!got.length) break;
      out = out.concat(got);
      total = typeof d.total === "number" ? d.total : out.length;
    }
    return out;
  }
  // The letter a name is listed under: A–Z, else # (numbers, signs).
  function letterOf(name) {
    var c = String(name || "").trim().charAt(0).toUpperCase();
    if (c.normalize) c = c.normalize("NFD").charAt(0);
    return c >= "A" && c <= "Z" ? c : "#";
  }
  // The letters a long list holds, to jump by: OK on one goes to the first
  // name under it. A list of three rows or fewer has none.
  function letterStrip(parent, cells, names, r) {
    if (cells.length <= COLS * 3) return r;
    var first = {};
    names.forEach(function (n, i) { var l = letterOf(n); if (!(l in first)) first[l] = i; });
    var order = ["#"].concat("ABCDEFGHIJKLMNOPQRSTUVWXYZ".split(""))
      .filter(function (l) { return l in first; });
    if (order.length < 3) return r;
    var row = el("div", "letters");
    order.forEach(function (l, i) {
      var b = el("div", "lt f", l);
      b.dataset.r = r; b.dataset.c = i;
      b._action = function () {
        var at = focusables.indexOf(cells[first[l]]);
        if (at >= 0) { fi = at; paintFocus(); }
      };
      row.appendChild(b);
    });
    parent.appendChild(row);
    return r + 1;
  }
  async function openArtists() {
    listLoading();
    var all;
    try { all = await fetchAll("/library/music/artists", "artists"); }
    catch (e) { return errScreen("Couldn't load artists."); }
    setCrumbs("Home › <b>Artists</b>");
    var s = document.getElementById("s-list"); s.innerHTML = "";
    s.appendChild(el("h1", null, "Artists"));
    var names = all.map(function (a) { return a.artist || a.artist_key || "Unknown"; });
    var cells = all.map(function (a, i) {
      return card(a.poster_url, names[i], plural(a.album_count || 0, "album", "albums"), true,
        function () { openArtist(a.artist || a.artist_key); }, i);
    });
    var r = letterStrip(s, cells, names, 0);
    var g = el("div", "grid g-cards");
    cells.forEach(function (c) { g.appendChild(c); });
    s.appendChild(g);
    r = rowsFromGrid(g, COLS, r); tagBarFocus(r);
    fi = 0; collectFocus();
  }
  // Albums A–Z, or newest to oldest by the year they came out (2026-12-10);
  // the choice is kept on this TV.
  var albumSort = "name";
  try { albumSort = localStorage.getItem("krevon.music.albumSort") === "newest" ? "newest" : "name"; } catch (e) {}
  async function openAlbums() {
    listLoading();
    var all;
    try { all = await fetchAll("/library/music/albums?sort=" + albumSort, "albums"); }
    catch (e) { return errScreen("Couldn't load albums."); }
    setCrumbs("Home › <b>Albums</b>");
    var s = document.getElementById("s-list"); s.innerHTML = "";
    s.appendChild(el("h1", null, "Albums"));
    var br = el("div", "btnrow sortrow");
    [["name", "A–Z"], ["newest", "Newest first"]].forEach(function (o, i) {
      var b = el("button", "btn f " + (albumSort === o[0] ? "" : "sec"), o[1]);
      b.dataset.r = 0; b.dataset.c = i;
      b._action = function () {
        if (albumSort === o[0]) return;
        albumSort = o[0];
        try { localStorage.setItem("krevon.music.albumSort", albumSort); } catch (e) {}
        nav.pop(); openAlbums();
      };
      br.appendChild(b);
    });
    s.appendChild(br);
    var names = all.map(function (a) { return a.album || "Unknown"; });
    var cells = all.map(function (a, i) {
      return card(a.poster_url, names[i], (a.artist || "") + (a.year ? " · " + a.year : ""), false,
        function () { openArtist(a.artist || a.artist_key, a.album_raw || a.album); }, i);
    });
    // By letter only while they are in that order.
    var r = albumSort === "name" ? letterStrip(s, cells, names, 1) : 1;
    var g = el("div", "grid g-cards");
    cells.forEach(function (c) { g.appendChild(c); });
    s.appendChild(g);
    r = rowsFromGrid(g, COLS, r); tagBarFocus(r);
    fi = 0; collectFocus();
  }

  // ---- PLAYLISTS ------------------------------------------------------
  async function openPlaylists() {
    listLoading();
    var data;
    try { data = await jget("/library/music/playlists"); }
    catch (e) { return errScreen("Couldn't load playlists."); }
    setCrumbs("Home › <b>Playlists</b>");
    var s = document.getElementById("s-list"); s.innerHTML = "";
    s.appendChild(el("h1", null, "Playlists"));
    var g = el("div", "grid g-cards");
    (data.playlists || []).forEach(function (p, i) {
      g.appendChild(card(p.poster_url, p.name, plural(p.track_count || 0, "song", "songs"), false,
        function () { openPlaylist(p.id); }, i));
    });
    g.appendChild(signCard("＋", "New playlist", "Name it on screen", function () {
      oskPrompt("Name the playlist", "", async function (name) {
        await jpost("/library/music/playlists", { name: name });
        nav.pop(); openPlaylists();
      });
    }));
    s.appendChild(g);
    var r = rowsFromGrid(g, COLS, 0); tagBarFocus(r);
    fi = 0; collectFocus();
  }
  // A Krevon mix's card: four of its covers, its number, the K, its name.
  function mixCard(m) {
    var c = el("div", "card mix f");
    var col = el("div", "art collage");
    (m.arts.length ? m.arts : [null]).concat([null, null, null]).slice(0, 4).forEach(function (u, i) {
      var q = el("span", bclass(i));
      if (u) {
        var img = new Image();
        img.loading = "lazy"; img.decoding = "async";
        img.src = sized(u, 240);
        img.onerror = function () { img.remove(); };
        q.appendChild(img);
      }
      col.appendChild(q);
    });
    col.appendChild(el("em", "ch", "MIX " + m.number));
    col.appendChild(el("em", "km", "K"));
    col.appendChild(el("b", null, m.name));
    c.appendChild(col);
    c.appendChild(el("div", "meta", m.detail + " · " + m.track_count + (m.track_count === 1 ? " song" : " songs")));
    c._art = m.arts[0];
    c._action = function () { playMix(m); };
    return c;
  }
  // Every Krevon mix (Home shows today's).
  function openMixes(mixes) {
    setCrumbs("Home › <b>Krevon mixes</b>");
    showScreen("s-list");
    var s = document.getElementById("s-list"); s.innerHTML = "";
    s.appendChild(el("h1", null, "Krevon mixes"));
    var g = el("div", "grid g-cards");
    mixes.forEach(function (m) { g.appendChild(mixCard(m)); });
    s.appendChild(g);
    var r = rowsFromGrid(g, COLS, 0); tagBarFocus(r);
    fi = 0; collectFocus();
  }

  async function openPlaylist(pid) {
    listLoading();
    var d;
    try { d = await jget("/library/music/playlists/" + pid); }
    catch (e) { return errScreen("Couldn't load that playlist."); }
    setCrumbs("Playlists › <b>" + esc(d.name) + "</b>");
    var s = document.getElementById("s-detail"); s.innerHTML = "";
    showScreen("s-detail");
    var tracks = (d.tracks || []).map(function (t) {
      return {
        path: t.path || t.realpath, title: t.track_title || "Untitled",
        artist: t.artist, album: t.album, art: t.art,
        entry_id: t.entry_id, duration: t.duration,
        position: t.position
      };
    });
    paintBackdrop({ art: d.tracks && d.tracks[0] && d.tracks[0].art });
    var head = el("div", "albhead");
    head.appendChild(artBox(d.tracks && d.tracks[0] && d.tracks[0].art, 0, false, 800));
    var info = el("div", "info");
    info.appendChild(el("div", "kick", "Playlist"));
    info.appendChild(el("h1", null, d.name));
    info.appendChild(el("div", "sub", plural(tracks.length, "song", "songs")));
    var br = el("div", "btnrow");
    var pb = playButton();
    pb._action = function () {
      if (tracks.length) {
        play(tracks, 0, true);
        recordRecent("playlist", pid, d.name,
          d.tracks && d.tracks[0] && d.tracks[0].art);
      } else { toast("Playlist is empty"); }
    };
    var rn = el("button", "btn sec f", "Rename");
    rn._action = function () {
      oskPrompt("Rename playlist", d.name, async function (name) {
        await jput("/library/music/playlists/" + pid, { name: name });
        openPlaylist(pid);
      });
    };
    var dl = el("button", "btn sec f", "Delete");
    dl._action = async function () {
      await jdel("/library/music/playlists/" + pid);
      toast("Deleted “" + d.name + "”");
      goBack();
    };
    var lkb = likeButton("playlist", { playlist_id: Number(pid) }, d.name);
    br.appendChild(pb); if (lkb) br.appendChild(lkb); br.appendChild(rn); br.appendChild(dl);
    info.appendChild(br); head.appendChild(info); s.appendChild(head);

    var tl = el("div", "tracks");
    if (!tracks.length) {
      tl.appendChild(el("div", "loading",
        "Empty — add songs from an album or track."));
    }
    tracks.forEach(function (t, i) {
      var wrap = el("div", "trkwrap");
      var row = el("div", "trk f");
      row.appendChild(el("div", "n", String(i + 1)));
      row.appendChild(el("div", null,
        t.title + (t.artist ? "  ·  " + t.artist : "")));
      row.appendChild(el("div", "d", t.duration ? fmt(t.duration) : ""));
      row._action = function () {
        play(tracks, i, true);
        recordRecent("playlist", pid, d.name,
          d.tracks && d.tracks[0] && d.tracks[0].art);
      };
      var rm = el("div", "rowbtn f", "－");
      rm._action = async function () {
        await jdel("/library/music/playlists/" + pid +
          "/tracks/" + t.position);
        openPlaylist(pid);
      };
      row.dataset.r = 1 + i; row.dataset.c = 0;
      rm.dataset.r = 1 + i; rm.dataset.c = 1;
      wrap.appendChild(row); wrap.appendChild(rm);
      tl.appendChild(wrap);
    });
    s.appendChild(tl);
    [pb, lkb, rn, dl].filter(Boolean).forEach(function (e, i) { e.dataset.r = 0; e.dataset.c = i; });
    tagBarFocus(1 + tracks.length);
    fi = 0; collectFocus();
  }

  // ---- LIKED: the page (2026-12-17) ----------------------------------
  // Everything this person marked, the newest first of each kind: the
  // liked playlists, albums and artists as cards, then the songs. － beside
  // a song takes it off; a card's own page has its Like key.
  function likedLine(d) {
    return [plural(d.songs.length, "song", "songs"), plural((d.playlists || []).length, "playlist", "playlists"),
            plural((d.albums || []).length, "album", "albums"), plural((d.artists || []).length, "artist", "artists")]
      .filter(function (x) { return x.charAt(0) !== "0"; }).join(" · ");
  }
  // One kind at a time or all of them (2026-12-17): keys under the heading,
  // only the kinds with something in them, and only when there is more
  // than one. The kind picked stays while Music is open.
  var likedKind = "all";
  async function showLiked(at, picked) {
    listLoading();
    var d = await likedLoad();
    if (!d) return errScreen("Couldn't load what you like.");
    setCrumbs("Home › <b>Liked</b>");
    showScreen("s-list");
    var s = document.getElementById("s-list"); s.innerHTML = "";
    s.appendChild(el("h1", null, "Liked"));
    var songs = (d.songs || []).map(listTrack);
    var any = songs.length || (d.playlists || []).length || (d.albums || []).length || (d.artists || []).length;
    var say = el("div", "sub", any ? likedLine(d) + ", the newest first"
      : "Nothing liked yet. ＋ on On air likes the song playing; an artist's, an album's and a playlist's page have Like.");
    say.style.margin = "0 0 2vh";
    s.appendChild(say);
    var r = 0;
    var kinds = [["songs", "Songs", songs.length], ["playlists", "Playlists", (d.playlists || []).length],
                 ["albums", "Albums", (d.albums || []).length], ["artists", "Artists", (d.artists || []).length]]
      .filter(function (k) { return k[2] > 0; });
    var only = kinds.length > 1 && kinds.some(function (k) { return k[0] === likedKind; }) ? likedKind : "all";
    var chosen = null;
    if (kinds.length > 1) {
      var kr = el("div", "btnrow");
      [["all", "All"]].concat(kinds).forEach(function (k, i) {
        var b = el("button", "btn f" + (k[0] === only ? "" : " sec"), k[1]);
        if (k[0] === only) chosen = b;
        b._action = function () { likedKind = k[0]; showLiked(null, true); };
        b.dataset.r = 0; b.dataset.c = i;
        kr.appendChild(b);
      });
      kr.style.margin = "0 0 1vh";
      s.appendChild(kr);
      r = 1;
    }
    function shown(kind) { return only === "all" || only === kind; }
    if (songs.length && shown("songs")) {
      var br = el("div", "btnrow");
      var pb = playButton(); pb._action = function () { play(songs, 0, true); };
      var sb = el("button", "btn sec f", "Shuffle"); sb._action = function () { play(shuffledCopy(songs), 0, true); };
      [pb, sb].forEach(function (e, i) { e.dataset.r = r; e.dataset.c = i; br.appendChild(e); });
      s.appendChild(br);
      r += 1;
    }
    function cards(kind, title, list, make) {
      if (!list.length || !shown(kind)) return;
      if (only === "all") s.appendChild(el("h2", null, title));
      var g = el("div", "grid g-cards");
      list.forEach(function (x, i) { g.appendChild(make(x, i)); });
      s.appendChild(g);
      r = rowsFromGrid(g, COLS, r);
    }
    cards("playlists", "Playlists", d.playlists || [], function (p, i) {
      return card(p.poster_url, p.name, plural(p.track_count || 0, "song", "songs"), false, function () { openPlaylist(p.id); }, i);
    });
    cards("albums", "Albums", d.albums || [], function (a, i) {
      return card(a.poster_url, a.album || "Unknown", (a.artist || "") + (a.year ? " · " + a.year : ""), false,
        function () { openArtist(a.artist, a.album_raw || a.album); }, i);
    });
    cards("artists", "Artists", d.artists || [], function (a, i) {
      return card(a.poster_url, a.artist, plural(a.album_count || 0, "album", "albums"), true, function () { openArtist(a.artist); }, i);
    });
    var tl = el("div", "tracks");
    if (songs.length && shown("songs")) {
      if (only === "all" && kinds.length > 1) s.appendChild(el("h2", null, "Songs"));
      var first = r;
      songs.forEach(function (t, i) {
        tl.appendChild(songRow(t, i, first + i, function () { play(songs, i, true); },
          ["－", async function () {
            if (await likedSet("song", { entry_id: t.entry_id }, false, t.title)) showLiked(i);
          }]));
      });
      s.appendChild(tl);
      r += songs.length;
    }
    tagBarFocus(r);
    fi = 0; collectFocus();
    // Back where it was after a song was taken off.
    // A kind was just picked: the focus stays on its key.
    if (picked && chosen) {
      var kf = focusables.indexOf(chosen);
      if (kf >= 0) { fi = kf; paintFocus(); }
    }
    if (at != null && songs.length && shown("songs")) {
      var rows = tl.querySelectorAll(".trk");
      var k = focusables.indexOf(rows[Math.min(at, rows.length - 1)]);
      if (k >= 0) { fi = k; paintFocus(); reveal(focusables[fi]); }
    }
  }
  function openLiked() { nav.push(showLiked); return showLiked(); }

  // ---- PODCASTS (2026-12-17) ------------------------------------------
  // The shows a person follows, their episodes and their place in each
  // are the server's (/library/music/podcasts). An episode is a queue
  // item whose path is "podcast:<its number>": the TV's player takes its
  // audio from the server, and this page tells the server the place.
  var POD = "/library/music/podcasts";
  function podLength(seconds) {
    var m = Math.round((seconds || 0) / 60);
    if (m < 60) return Math.max(1, m) + " min";
    return m % 60 ? Math.floor(m / 60) + " hr " + (m % 60) + " min" : (m / 60) + " hr";
  }
  var POD_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function podDay(stamp) {
    var d = stamp ? new Date(String(stamp).replace(" ", "T") + "Z") : null;
    return d && !isNaN(d) ? POD_MONTHS[d.getMonth()] + " " + d.getDate() : "";
  }
  // The episode's number when a queue item is an episode, else null.
  function episodeOf(t) {
    var m = /^podcast:(\d+)$/.exec(String((t && t.path) || ""));
    return m ? parseInt(m[1], 10) : null;
  }
  function episodeTrack(e, show) {
    return { path: "podcast:" + e.id, title: e.title, artist: (show && show.title) || e.show_title || "", album: "",
             art: (show && show.art) || e.art || null, duration: e.duration, start: e.started ? e.position : 0 };
  }
  // Play from that episode; in a show's own list the newer ones follow it.
  function playEpisodes(list, i, show, whole) {
    var from = whole ? list.slice(0, i + 1).reverse() : [list[i]];
    var tracks = from.map(function (e) { return episodeTrack(e, show); });
    return play(tracks, 0, true, "", tracks[0].start);
  }
  // An episode's row: OK plays it; the key beside it marks it played (✓)
  // or takes the mark off (－).
  function episodeRow(e, r, show, onPlay, again) {
    var left = e.started && e.duration ? podLength(Math.max(0, e.duration - e.position)) + " left"
      : (e.duration ? podLength(e.duration) : "");
    var line = [podDay(e.published_at), left, e.played ? "Played" : ""].filter(Boolean).join(" · ");
    return songRow({ title: e.title, artist: show ? "" : e.show_title, album: line,
                     art: (show && show.art) || e.art, duration: 0 }, r, r, onPlay,
      [e.played ? "－" : "✓", async function () {
        var res = null;
        try { res = await jpost(POD + "/place", { episode_id: e.id, position: 0, played: !e.played }); } catch (x) { res = null; }
        if (res && res.ok) again(); else toast("Couldn't change that");
      }]);
  }
  // Back on the row it was on after a list is drawn again.
  function backToRow(at) {
    if (at == null) return;
    var rows = document.querySelectorAll("#s-list .trk");
    if (!rows.length) return;
    var k = focusables.indexOf(rows[Math.min(at, rows.length - 1)]);
    if (k >= 0) { fi = k; paintFocus(); reveal(focusables[fi]); }
  }
  async function showPodcasts(at) {
    var turn = listLoading();
    var d;
    try { d = await jget(POD); } catch (e) { return listLeft(turn) ? null : errScreen("Couldn't load your podcasts."); }
    if (listLeft(turn)) return;
    setCrumbs("Home › <b>Podcasts</b>");
    showScreen("s-list");
    var s = document.getElementById("s-list"); s.innerHTML = "";
    s.appendChild(el("h1", null, "Podcasts"));
    var shows = d.shows || [], going = d["continue"] || [], fresh = (d["new"] || []).slice(0, 20);
    if (!shows.length && !going.length) {
      var say = el("div", "sub", "No podcasts yet. Find a show by name or pick one of the shows to try: its episodes are here on every screen of yours.");
      say.style.margin = "0 0 2vh";
      s.appendChild(say);
    }
    var br = el("div", "btnrow");
    var fb = el("button", "btn f", "Find a show");
    fb._action = function () { openPodcastFind(); };
    fb.dataset.r = 0; fb.dataset.c = 0;
    br.appendChild(fb); s.appendChild(br);
    var r = 1, n = 0;
    function rows(title, list) {
      if (!list.length) return;
      s.appendChild(el("h2", null, title));
      var tl = el("div", "tracks");
      list.forEach(function (e, i) {
        var mine = n + i;
        tl.appendChild(episodeRow(e, r + i, null, function () { playEpisodes(list, i, null, false); },
          function () { showPodcasts(mine); }));
      });
      s.appendChild(tl);
      r += list.length; n += list.length;
    }
    rows("Continue", going);
    if (shows.length) {
      var sc = shows.slice(0, ROW_MOST).map(function (sh, i) {
        return card(sh.art, sh.title, sh.unplayed ? sh.unplayed + " to play" : "All played", false,
          function () { openPodcast(sh.id); }, i);
      });
      if (shows.length > ROW_MOST) {
        sc.push(signCard("≡", "All shows", plural(shows.length, "show", "shows"), function () { openPodcastShows(); }));
      }
      r = rail(s, "Your shows", sc, r);
    }
    rows("New episodes", fresh);
    tagBarFocus(r);
    fi = 0; collectFocus();
    backToRow(at);
  }
  function openPodcasts() { nav.push(showPodcasts); return showPodcasts(); }
  // Every show followed, a grid ("All shows").
  async function showPodcastShows() {
    var turn = listLoading();
    var d;
    try { d = await jget(POD); } catch (e) { return listLeft(turn) ? null : errScreen("Couldn't load your podcasts."); }
    if (listLeft(turn)) return;
    setCrumbs("Home › Podcasts › <b>Your shows</b>");
    showScreen("s-list");
    var s = document.getElementById("s-list"); s.innerHTML = "";
    s.appendChild(el("h1", null, "Your shows"));
    var g = el("div", "grid g-cards");
    (d.shows || []).forEach(function (sh, i) {
      g.appendChild(card(sh.art, sh.title, sh.unplayed ? sh.unplayed + " to play" : "All played", false,
        function () { openPodcast(sh.id); }, i));
    });
    s.appendChild(g);
    tagBarFocus(rowsFromGrid(g, COLS, 0));
    fi = 0; collectFocus();
  }
  function openPodcastShows() { nav.push(showPodcastShows); return showPodcastShows(); }
  // A show: Play or Resume (the episode part way through, else the newest
  // not played), Following, and its episodes, the newest first.
  async function showPodcast(id, at) {
    var turn = listLoading();
    var d;
    try { d = await jget(POD + "/shows/" + encodeURIComponent(id) + "?limit=200"); }
    catch (e) { return listLeft(turn) ? null : errScreen("Couldn't load this show."); }
    if (listLeft(turn)) return;
    setCrumbs("Home › Podcasts › <b>" + esc(d.title) + "</b>");
    showScreen("s-list");
    var s = document.getElementById("s-list"); s.innerHTML = "";
    s.appendChild(el("h1", null, d.title));
    var eps = d.episodes || [];
    var say = el("div", "sub", [d.author, plural(d.total || eps.length, "episode", "episodes")].filter(Boolean).join(" · "));
    s.appendChild(say);
    if (d.problem) s.appendChild(el("div", "sub", "New episodes couldn't be looked for: " + d.problem));
    var next = eps.filter(function (e) { return e.started; })[0] || eps.filter(function (e) { return !e.played; })[0] || eps[0];
    var br = el("div", "btnrow");
    var keys = [];
    if (next) {
      var pb = el("button", "btn f", next.started ? "▶ Resume" : "▶ Play");
      pb._action = function () { playEpisodes(eps, eps.indexOf(next), d, true); };
      keys.push(pb);
    }
    var fb = el("button", "btn sec f", d.following ? "✓ Following" : "Follow");
    fb._action = async function () {
      var res = null;
      try {
        res = d.following ? await jpost(POD + "/unfollow", { show_id: d.id })
                          : await jpost(POD + "/follow", { feed_url: d.feed_url });
      } catch (e) { res = null; }
      if (!res) { toast("Couldn't change that"); return; }
      if (d.following) { toast("No longer following " + d.title); goBack(); } else showPodcast(id);
    };
    keys.push(fb);
    keys.forEach(function (e, i) { e.dataset.r = 0; e.dataset.c = i; br.appendChild(e); });
    br.style.margin = "1.852vh 0 2vh";
    s.appendChild(br);
    var tl = el("div", "tracks");
    eps.forEach(function (e, i) {
      tl.appendChild(episodeRow(e, 1 + i, d, function () { playEpisodes(eps, i, d, true); },
        function () { showPodcast(id, i); }));
    });
    s.appendChild(tl);
    tagBarFocus(1 + eps.length);
    fi = 0; collectFocus();
    backToRow(at);
  }
  function openPodcast(id) {
    var page = function (at) { return showPodcast(id, at); };
    nav.push(page);
    return page();
  }
  // Finding a show: a name asks the directory; with none, the shows to
  // try. OK on a show follows it (one followed already opens).
  var podFind = "";
  async function showPodcastFind(at) {
    var turn = listLoading();
    var q = podFind, found = [], said = "";
    try {
      found = ((await jget(q ? POD + "/search?q=" + encodeURIComponent(q) : POD + "/suggestions")) || {}).results || [];
    } catch (e) { said = "The podcast directory didn't answer."; }
    if (listLeft(turn)) return;
    if (q && !found.length && !said) said = "No show of that name.";
    setCrumbs("Home › Podcasts › <b>Find a show</b>");
    showScreen("s-list");
    var s = document.getElementById("s-list"); s.innerHTML = "";
    s.appendChild(el("h1", null, "Find a show"));
    var br = el("div", "btnrow");
    var keys = [el("button", "btn f", "Search by name")];
    keys[0]._action = function () {
      oskPrompt("A show's name", "", function (text) { podFind = text; showPodcastFind(); }, true);
    };
    if (q) {
      var tb = el("button", "btn sec f", "Shows to try");
      tb._action = function () { podFind = ""; showPodcastFind(); };
      keys.push(tb);
    }
    keys.forEach(function (e, i) { e.dataset.r = 0; e.dataset.c = i; br.appendChild(e); });
    br.style.margin = "0 0 2vh";
    s.appendChild(br);
    if (said) s.appendChild(el("div", "sub", said));
    if (found.length) {
      s.appendChild(el("h2", null, q ? "Shows named “" + q + "”" : "Shows to try"));
      var tl = el("div", "tracks");
      found.forEach(function (f, i) {
        var act = async function () {
          if (f.following) { openPodcast(f.show_id); return; }
          toast("Reading " + f.title + "…");
          var res = null;
          try {
            res = await jpost(POD + "/follow", { feed_url: f.feed_url, found: {
              apple_id: f.apple_id, author: f.author, image_url: f.image_url, genres: f.genres || [] } });
          } catch (e) { res = null; }
          if (!res || !res.show) { toast("Couldn't follow " + f.title + " just now"); return; }
          toast("Following " + f.title);
          showPodcastFind(i);
        };
        tl.appendChild(songRow({ title: f.title, artist: f.author, album: f.category, art: f.art, duration: 0 },
          i, 1 + i, act, [f.following ? "✓" : "＋", act]));
      });
      s.appendChild(tl);
    }
    tagBarFocus(1 + found.length);
    fi = 0; collectFocus();
    backToRow(at);
  }
  function openPodcastFind() { podFind = ""; nav.push(showPodcastFind); return showPodcastFind(); }

  // ---- LISTENING HISTORY (2026-12-14) -------------------------------
  // What this person heard, the last heard first: their radio, their mixes
  // and "Your most played" go by it. The key beside a song takes it, its
  // album or its artist back out (an artist tried once and not liked would
  // otherwise go on being counted).
  async function showHistory(at) {
    listLoading();
    var d;
    try { d = await jget("/library/music/history?limit=200"); }
    catch (e) { return errScreen("Couldn't load your listening history."); }
    // The artists never picked for this person (an older server has none).
    var never = [];
    try { never = ((await jget("/library/music/never")) || {}).artists || []; } catch (e) { never = []; }
    setCrumbs("Home › <b>Listening history</b>");
    showScreen("s-list");
    var s = document.getElementById("s-list"); s.innerHTML = "";
    s.appendChild(el("h1", null, "Listening history"));
    var songs = (d.history || []).map(listTrack);
    var say = el("div", "sub", songs.length
      ? "Your radio, your mixes and “Your most played” go by these. Press － beside a song to take it, its album or its artist out."
      : "Nothing is kept. The songs you play will be listed here.");
    say.style.margin = "0 0 2vh";
    s.appendChild(say);
    var tl = el("div", "tracks");
    songs.forEach(function (t, i) {
      tl.appendChild(songRow(t, i, i, function () { play(songs, i, true); },
        ["－", function () { openForget(t, function () { showHistory(i); }); }]));
    });
    s.appendChild(tl);
    // Never picked for them: OK on one lets Krevon pick that artist again.
    if (never.length) {
      s.appendChild(el("h2", null, "Never picked for you"));
      var nsay = el("div", "sub", "Krevon radio and the mixes leave these artists out. Press OK on one to allow it again.");
      nsay.style.margin = "0 0 2vh";
      s.appendChild(nsay);
      var nl = el("div", "tracks");
      never.forEach(function (a, i) {
        var row = el("div", "pl-row f");
        row.appendChild(el("div", null, a.artist));
        row.appendChild(el("div", "pm", "allow again"));
        row.dataset.r = songs.length + i; row.dataset.c = 0;
        row._action = async function () {
          var res = null;
          try { res = await jpost("/library/music/never", { artist: a.artist, never: false }); } catch (e) { res = null; }
          toast(res && res.ok ? "Krevon may pick " + a.artist + " again" : "Couldn't change that");
          if (res && res.ok) showHistory(at);
        };
        nl.appendChild(row);
      });
      s.appendChild(nl);
    }
    tagBarFocus(songs.length + never.length);
    fi = 0; collectFocus();
    // Back where it was after something was taken out.
    if (at && songs.length) {
      var rows = tl.querySelectorAll(".trk");
      var k = focusables.indexOf(rows[Math.min(at, rows.length - 1)]);
      if (k >= 0) { fi = k; paintFocus(); reveal(focusables[fi]); }
    }
  }
  function openHistory() { nav.push(showHistory); return showHistory(); }
  // What to take out: the song, its album, or everything by its artist
  // (`t`: a song; one with only an artist offers the artist).
  function openForget(t, done) {
    openModal(function (sheet) {
      sheet.appendChild(el("h2", null, "Take out of your listening history"));
      var rows = [];
      if (t.entry_id != null) rows.push(["This song", t.title, { kind: "song", entry_id: t.entry_id }]);
      if (t.album && t.artist) rows.push(["The album", t.album, { kind: "album", artist: t.artist, album: t.album }]);
      if (t.artist) rows.push(["Everything by", t.artist, { kind: "artist", artist: t.artist }]);
      // And never picked again: out of their history, and left out of
      // their radio and mixes from here on (krevon/music_never.py).
      if (t.artist) rows.push(["Never pick for me", t.artist, { never: t.artist }]);
      rows.push(["Leave it as it is", "", null]);
      rows.forEach(function (x, i) {
        var row = el("div", "pl-row f");
        row.appendChild(el("div", null, x[0]));
        row.appendChild(el("div", "pm", x[1]));
        row.dataset.r = i; row.dataset.c = 0;
        row._action = async function () {
          if (!x[2]) { closeModal(); return; }
          var res = null;
          try {
            res = x[2].never ? await jpost("/library/music/never", { artist: x[2].never, never: true })
              : await jpost("/library/music/history/forget", x[2]);
          } catch (e) { res = null; }
          closeModal();
          toast(!(res && res.ok) ? "Couldn't do that"
            : x[2].never ? "Krevon won't pick " + x[2].never + " for you" : "Taken out of your history");
          if (res && res.ok && done) done();
        };
        sheet.appendChild(row);
      });
    });
  }

  // ---- DETAIL (artist → albums; or jump to one album) ----------------
  // 2026-12-12: an artist's page as a show's is. A large picture, the years
  // and kinds of music their songs give, what the library says about them,
  // Play, Shuffle and Radio; the songs of theirs this person plays most;
  // the albums, the singles and EPs; artists like them (from the server's
  // radio). It was a small picture, a line of counts and four wide cards.
  function songRow(t, n, r, onPlay, side) {
    var wrap = el("div", "trkwrap");
    var row = el("div", "trk art-row f");
    var c = el("div", "c");
    if (t.art) c.style.backgroundImage = cssUrl(sized(t.art, 160));
    row.appendChild(c);
    var mid = el("div", null, t.title);
    if (t.album || t.artist) mid.appendChild(el("div", "meta", [t.artist, t.album].filter(Boolean).join(" · ")));
    row.appendChild(mid);
    row.appendChild(el("div", "d", t.duration ? fmt(t.duration) : ""));
    row._action = onPlay;
    // The key beside the song: add it to a playlist, or what the list says
    // (`side`: [sign, what it does]).
    var add = el("div", "rowbtn f", side ? side[0] : "＋");
    add._action = side ? side[1] : function () { if (t.entry_id != null) openAddPicker([t.entry_id], t.title); };
    row.dataset.r = r; row.dataset.c = 0;
    add.dataset.r = r; add.dataset.c = 1;
    wrap.appendChild(row); wrap.appendChild(add);
    return wrap;
  }
  // The keys the arrows reach, taken again after a row arrived late; the
  // focus stays on what it was on.
  function refocus() {
    var cur = focusables[fi];
    collectFocus();
    var at = focusables.indexOf(cur);
    if (at >= 0 && at !== fi) { fi = at; paintFocus(); }
  }
  async function openArtist(name, focusAlbumRaw) {
    listLoading();
    var d;
    try { d = await jget("/library/music/artists/" + encodeURIComponent(name)); }
    catch (e) { return errScreen("Couldn't load " + name + "."); }
    if (focusAlbumRaw) {
      var alb = (d.albums || []).filter(function (x) {
        return (x.album_raw || x.album) === focusAlbumRaw || x.album === focusAlbumRaw;
      })[0] || (d.albums || [])[0];
      return renderAlbum(d, alb);
    }
    setCrumbs("Artists › <b>" + esc(d.artist) + "</b>");
    var s = document.getElementById("s-detail"); s.innerHTML = "";
    showScreen("s-detail");
    paintBackdrop({ art: d.poster_url });
    var head = el("div", "albhead");
    head.appendChild(artBox(d.poster_url, 0, true, 800));
    var info = el("div", "info");
    info.appendChild(el("div", "kick", "Artist"));
    info.appendChild(el("h1", null, d.artist));
    // "1994–2023 · Punk, Pop Punk · 12 albums · 4 singles · 1 EP · 140 songs":
    // the years and kinds from the songs' own tags (a server from before
    // gives neither), the counts from each release's kind.
    var facts = [];
    if (d.years && d.years[0]) facts.push(d.years[0] === d.years[1] ? String(d.years[0]) : d.years[0] + "–" + d.years[1]);
    if (d.genres && d.genres.length) facts.push(d.genres.slice(0, 3).join(", "));
    [["album", "album", "albums"], ["single", "single", "singles"], ["ep", "EP", "EPs"]].forEach(function (k) {
      var n = (d.albums || []).filter(function (al) { return (al.kind || "album") === k[0]; }).length;
      if (n) facts.push(plural(n, k[1], k[2]));
    });
    facts.push(plural(d.track_count || 0, "song", "songs"));
    info.appendChild(el("div", "sub", facts.join(" · ")));
    if (d.description) info.appendChild(el("div", "about", d.description));
    var br = el("div", "btnrow");
    var allTracks = [];
    (d.albums || []).forEach(function (al) {
      (al.tracks || []).forEach(function (t) {
        allTracks.push(trackObj(t, d.artist, al.album, al.album_art_url));
      });
    });
    var recorded = function () {
      recordRecent("artist", d.artist || d.artist_key, d.artist, d.poster_url);
    };
    var pb = playButton();
    pb._action = function () { play(allTracks, 0, true); recorded(); };
    var sb = el("button", "btn sec f", "Shuffle");
    sb._action = function () { play(shuffledCopy(allTracks), 0, true); recorded(); };
    var rb = radioButton("artist", d.artist || d.artist_key);
    var lkb = likeButton("artist", { artist: d.artist || d.artist_key }, d.artist);
    var headKeys = [pb, sb, rb, lkb].filter(Boolean);
    headKeys.forEach(function (e, i) { e.dataset.r = 0; e.dataset.c = i; br.appendChild(e); });
    info.appendChild(br);
    head.appendChild(info);
    s.appendChild(head);
    // The songs of theirs this person plays most: filled in when the
    // server answers (rows 1 to 5 are kept for them).
    var mostBox = el("div");
    s.appendChild(mostBox);
    // Albums, then singles and EPs under their own heading (2026-12-11:
    // a single bought from a store is tagged as an album of one song and
    // sat among the real albums). "kind" is the server's (an older one
    // gives none: everything is an album).
    function albumCards(list) {
      var g = el("div", "grid g-cards");
      list.forEach(function (al, i) {
        var n = (al.tracks || []).length;
        var what = al.kind === "single" ? "Single" : al.kind === "ep" ? "EP · " + plural(n, "song", "songs") : plural(n, "song", "songs");
        // The album's year first (they come newest to oldest).
        g.appendChild(card(al.album_art_url, al.album, (al.year ? al.year + " · " : "") + what, false, function () {
          // Push the album view so Back returns to THIS artist's
          // album list (not all-artists). renderAlbum stays unwrapped
          // so the jump-straight-to-album path isn't double-pushed.
          nav.push(function () { renderAlbum(d, al); });
          renderAlbum(d, al);
        }, i));
      });
      return g;
    }
    var full = (d.albums || []).filter(function (al) { return !al.kind || al.kind === "album"; });
    var small = (d.albums || []).filter(function (al) { return al.kind && al.kind !== "album"; });
    var MOST = 5;
    var r = 1 + MOST;
    if (full.length) {
      s.appendChild(el("h2", null, "Albums"));
      var g = albumCards(full);
      s.appendChild(g);
      r = rowsFromGrid(g, COLS, r);
    }
    if (small.length) {
      s.appendChild(el("h2", null, "Singles & EPs"));
      var g2 = albumCards(small);
      s.appendChild(g2);
      r = rowsFromGrid(g2, COLS, r);
    }
    var likeBox = el("div");
    s.appendChild(likeBox);
    tagBarFocus(r + 1);
    fi = 0; collectFocus();
    var shown = function () { return s.classList.contains("on") && s.contains(mostBox); };
    var who = encodeURIComponent(d.artist || d.artist_key);
    jget("/library/music/artists/" + who + "/most-played?limit=" + MOST).then(function (got) {
      var songs = ((got && got.tracks) || []).map(listTrack).slice(0, MOST);
      if (!songs.length || !shown()) return;
      mostBox.appendChild(el("h2", null, "Your most played"));
      var tl = el("div", "tracks");
      songs.forEach(function (t, i) {
        tl.appendChild(songRow(t, i, 1 + i, function () { play(songs, i, true); recorded(); }));
      });
      mostBox.appendChild(tl);
      // Not for them after all: their plays of this artist out of what is
      // kept (the key is there only when there are some).
      var fb = el("button", "btn sec f", "Take out of my history");
      fb._action = function () {
        openForget({ artist: d.artist || d.artist_key }, function () { _oar(name, focusAlbumRaw); });
      };
      fb.dataset.r = 0; fb.dataset.c = headKeys.length; br.appendChild(fb);
      refocus();
    }).catch(function () {});
    // Artists like them: whose songs the server's radio plays beside theirs.
    jget("/library/music/radio?limit=80&kind=artist&ref=" + who).then(function (got) {
      var own = String(d.artist || "").toLowerCase(), seen = {}, like = [];
      ((got && got.tracks) || []).forEach(function (t) {
        var a = String(t.artist || ""), k = a.toLowerCase();
        if (!a || k === own || seen[k]) return;
        seen[k] = true; like.push(t);
      });
      if (like.length < 3 || !shown()) return;
      rail(likeBox, "More like " + d.artist, like.slice(0, 10).map(function (t, i) {
        return card(t.art, t.artist, null, true, function () { openArtist(t.artist); }, i);
      }), r);
      refocus();
    }).catch(function () {});
  }

  function renderAlbum(d, al) {
    showScreen("s-detail");
    setCrumbs("Artists › " + esc(d.artist) + " › <b>" + esc(al.album) + "</b>");
    var s = document.getElementById("s-detail"); s.innerHTML = "";
    paintBackdrop({ art: al.album_art_url });
    var tracks = (al.tracks || []).map(function (t) {
      return trackObj(t, d.artist, al.album, al.album_art_url);
    });
    var head = el("div", "albhead");
    head.appendChild(artBox(al.album_art_url, 0, false, 800));
    var info = el("div", "info");
    info.appendChild(el("div", "kick", al.kind === "single" ? "Single" : al.kind === "ep" ? "EP" : "Album"));
    info.appendChild(el("h1", null, al.album));
    var long = tracks.reduce(function (n, t) { return n + (t.duration || 0); }, 0);
    info.appendChild(el("div", "sub",
      d.artist + (al.year ? " · " + al.year : "") + " · " + plural(tracks.length, "song", "songs")
        + (long >= 60 ? " · " + Math.round(long / 60) + " min" : "")));
    var br = el("div", "btnrow");
    var pb = playButton();
    pb._action = function () { play(tracks, 0); };
    var sb = el("button", "btn sec f", "Shuffle");
    sb._action = function () { play(shuffledCopy(tracks), 0); };
    var ab = el("button", "btn sec f", "＋ Add to playlist");
    ab._action = function () {
      openAddPicker(tracks.map(function (t) { return t.entry_id; })
        .filter(function (x) { return x != null; }),
        al.album);
    };
    var rb = radioButton("album", (d.artist_key || d.artist) + "\x1f" + (al.album_raw || al.album));
    var lkb = likeButton("album", { artist: d.artist || d.artist_key, album: al.album_raw || al.album }, al.album);
    [pb, sb, ab, rb, lkb].filter(Boolean).forEach(function (e, i) { e.dataset.r = 0; e.dataset.c = i; br.appendChild(e); });
    info.appendChild(br);
    head.appendChild(info); s.appendChild(head);
    var tl = el("div", "tracks");
    tracks.forEach(function (t, i) {
      var wrap = el("div", "trkwrap");
      var row = el("div", "trk f");
      row.appendChild(el("div", "n", String(t.track_number || (i + 1))));
      row.appendChild(el("div", null, t.title));
      row.appendChild(el("div", "d", t.duration ? fmt(t.duration) : ""));
      row._action = function () { play(tracks, i); };
      var add = el("div", "rowbtn f", "＋");
      add._action = function () {
        if (t.entry_id != null) openAddPicker([t.entry_id], t.title);
      };
      row.dataset.r = 1 + i; row.dataset.c = 0;
      add.dataset.r = 1 + i; add.dataset.c = 1;
      wrap.appendChild(row); wrap.appendChild(add);
      tl.appendChild(wrap);
    });
    s.appendChild(tl);
    tagBarFocus(1 + tracks.length);
    fi = 0; collectFocus();
  }

  // ---- add-to-playlist picker ----------------------------------------
  function openAddPicker(entryIds, label) {
    if (!entryIds || !entryIds.length) { toast("Nothing to add"); return; }
    openModal(function (sheet) {
      sheet.appendChild(el("h2", null, "Add " +
        (entryIds.length === 1 ? "“" + (label || "track") + "”"
          : entryIds.length + " songs") + " to…"));
      // One song: Liked first (the ＋ beside a song is how a list likes it).
      if (entryIds.length === 1 && likedReady()) {
        var was = likedHas("song", { entry_id: entryIds[0] });
        var lr = el("div", "pl-row f");
        lr.appendChild(el("div", null, was ? "✓ Liked" : "＋ Liked"));
        lr.appendChild(el("div", "pm", was ? "take it off" : "the songs you like"));
        lr._action = function () {
          likedSet("song", { entry_id: entryIds[0] }, !was, label);
          closeModal();
        };
        sheet.appendChild(lr);
      }
      var nw = el("div", "pl-row f");
      nw.appendChild(el("div", null, "＋ New playlist"));
      nw.appendChild(el("div", "pm", "name it"));
      nw._action = function () {
        oskPrompt("Name the playlist", "", async function (name) {
          var r = await jpost("/library/music/playlists", { name: name });
          var pid = r && r.playlist && r.playlist.id;
          if (pid) {
            await jpost("/library/music/playlists/" + pid + "/tracks",
              { entry_ids: entryIds });
            toast("Added to " + name);
          } else { toast("Couldn't create playlist"); }
        });
      };
      sheet.appendChild(nw);
      jget("/library/music/playlists").then(function (d) {
        (d.playlists || []).forEach(function (p) {
          var row = el("div", "pl-row f");
          row.appendChild(el("div", null, p.name));
          row.appendChild(el("div", "pm", (p.track_count || 0) + " songs"));
          row._action = async function () {
            var res = await jpost(
              "/library/music/playlists/" + p.id + "/tracks",
              { entry_ids: entryIds });
            toast(res && res.added
              ? "Added to " + p.name
              : "Already in " + p.name);
            closeModal();
          };
          sheet.appendChild(row);
        });
        var items = sheet.querySelectorAll(".f");
        items.forEach(function (e, i) { e.dataset.r = i; e.dataset.c = 0; });
        collectFocus();
      });
    });
  }

  function trackObj(t, artist, album, art) {
    return {
      path: t.path || t.realpath, title: t.track_title || t.title || "Untitled",
      artist: artist, album: album, art: art,
      entry_id: t.id != null ? t.id : t.entry_id,
      track_number: t.track_number, duration: t.duration
    };
  }
  function esc(x) {
    return String(x == null ? "" : x).replace(/[&<>]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c];
    });
  }
  function errScreen(msg) {
    showScreen("s-list");
    document.getElementById("s-list").innerHTML =
      "<h1>Hmm.</h1><div class='loading'>" + esc(msg) +
      " Press Back and try again.</div>";
    fi = 0; collectFocus();
  }

  // ---- playback -------------------------------------------------------
  // Recently played is master-global (artists + playlists you hit
  // Play on). Fire-and-forget; clicking a recent entry navigates
  // there (not auto-play).
  function recordRecent(kind, ref, title, art) {
    if (!ref || !title) return;
    jpost("/library/music/recent", {
      kind: kind, ref: String(ref), title: title, art: art || null
    });
  }
  // `recorded`: the caller put an artist or playlist in Recently played.
  // Otherwise the album of the song that starts goes there (2026-12-09:
  // playing an album or a song left no trace), as every Krevon screen does.
  // `forPerson`: whose queue it is, when it carries on one a phone handed
  // over (keepGoing); a queue started on this screen is this TV's person's.
  async function play(tracks, startIndex, recorded, forPerson, startAt) {
    var resp = null;
    try {
      var body = {
        tracks: tracks.map(function (t) {
          return { path: t.path, title: t.title, artist: t.artist, album: t.album, art: t.art,
                   entry_id: t.entry_id, duration: t.duration };
        }),
        start_index: startIndex || 0
      };
      if (forPerson) body.person = forPerson;
      // An episode part way through starts where it was left.
      if (startAt > 5) body.start_time = startAt;
      resp = await jpost("/player/music/play", body);
    } catch (e) {}
    // The player took none of it (2026-12-12: a player that refused every
    // song left On air open on a song that never started, no time and no
    // sign on its key): say so and stay where we are, with what was
    // playing still the queue.
    if (!resp || resp.ok === false) {
      toast("That wouldn't play here. Try it again in a moment");
      return;
    }
    queue = tracks;
    comingKey = null; comingUp = null;
    var first = tracks[startIndex || 0];
    if (!recorded && first && first.artist && first.album) {
      recordRecent("album", first.artist + "\u001f" + first.album, first.album, first.art);
    }
    if (typeof resp.queue_id === "number") myQueueId = resp.queue_id;
    queueFor = forPerson || "";
    // The song starts from its beginning, playing: the player's word, a
    // second on, takes over.
    npClock = { time: startAt > 5 ? startAt : 0, at: Date.now(), paused: false, duration: (first && first.duration) || 0 };
    if (startAt > 5) seekHold = Date.now() + 2500;      // the player's 0:00 before its seek is not the place
    placeSaid = { id: null, at: 0, paused: false };
    npPos = startIndex || 0;
    saidPlayedPos = -1;
    endingQueue = false;
    paintNowPlaying();
    openNowPlaying();   // hitting Play jumps straight to the full view
  }
  function setNP(artId, tId, aId, t) {
    var artEl = document.getElementById(artId);
    if (!artEl) return;
    artEl.innerHTML = "";
    document.getElementById(tId).textContent =
      t ? t.title : "Nothing playing";
    document.getElementById(aId).textContent = t
      ? ((t.artist || "") + (t.album ? " — " + t.album : ""))
      : "Pick a song to start";
    if (t && t.art) {
      // On air's cover is half the screen's height; the bar's is small.
      var img = new Image(); img.src = sized(t.art, artId === "npx-art" ? 1200 : 160);
      img.onerror = function () { img.remove(); };
      artEl.appendChild(img);
    }
  }
  function paintNowPlaying() {
    var t = queue[npPos];
    setNP("np-art", "np-t", "np-a", t);          // bar
    setNP("npx-art", "npx-t", "npx-a", t);       // On air
    // On air puts the album on its own line under the artist.
    var na = document.getElementById("npx-a"), nal = document.getElementById("npx-al");
    if (na && nal) { na.textContent = t ? (t.artist || "") : ""; nal.textContent = t ? (t.album || "") : ""; }
    // The backdrop is On air's while it shows (another page keeps its own).
    if (document.getElementById("s-np").classList.contains("on")) paintBackdrop(t);
    syncBar();
    paintLike();
    paintShuffle(); paintRepeat();        // an episode's are 15 back and 30 on
    loadLyrics(episodeOf(t) != null ? null : t);
  }

  // ---- LYRICS (2026-12-09) ---------------------------------------------
  // From the owner's own files only (a .lrc beside the song, or its
  // tags). Timed lyrics follow the song: the line being sung is lit and
  // kept in the middle. Plain lyrics roll through at the song's pace.
  var lyr = { path: null, data: null };
  var lyrOn = true;
  try { lyrOn = localStorage.getItem("krevon.music.lyrics") !== "0"; } catch (e) {}
  // The player's time arrives once a second; it is carried on between.
  var npClock = { time: 0, at: 0, paused: true, duration: 0 };
  async function loadLyrics(t) {
    var path = t && t.path;
    if (path === lyr.path) { paintLyrics(); return; }
    lyr = { path: path, data: null, lit: -1 };
    paintLyrics();
    if (!path) return;
    var d = null;
    try { d = await jget("/library/music/lyrics?path=" + encodeURIComponent(path)); } catch (e) {}
    if (lyr.path !== path) return;           // the song changed meanwhile
    lyr.data = (d && d.lyrics && d.lyrics.lines && d.lyrics.lines.length) ? d.lyrics : null;
    paintLyrics();
    // The server has just gone to look these up (Lyrics lookup, when the
    // owner has it on): ask again in a little while, so they come while
    // the song is still playing.
    if (d && d.looking) setTimeout(function () { againLyrics(path, 1); }, 8000);
  }
  async function againLyrics(path, n) {
    if (lyr.path !== path) return;
    var d = null;
    try { d = await jget("/library/music/lyrics?path=" + encodeURIComponent(path)); } catch (e) {}
    if (lyr.path !== path) return;
    var got = (d && d.lyrics && d.lyrics.lines && d.lyrics.lines.length) ? d.lyrics : null;
    if (got && (!lyr.data || (got.synced && !lyr.data.synced))) {
      lyr.data = got;
      paintLyrics();
    } else if (n < 2 && d && d.looking) {
      setTimeout(function () { againLyrics(path, n + 1); }, 15000);
    }
  }
  function paintLyrics() {
    var s = document.getElementById("s-np");
    var box = document.getElementById("npx-lyr-lines");
    var key = document.getElementById("npx-lyrk");
    if (!s || !box) return;
    var has = !!lyr.data;
    if (key) {
      key.style.display = has ? "" : "none";
      key.classList.toggle("on", has && lyrOn);
      // Only reachable with the arrows when it is there.
      if (key.classList.contains("f") !== has) {
        key.classList.toggle("f", has);
        if (s.classList.contains("on")) collectFocus();
      }
    }
    s.classList.toggle("lyr", has && lyrOn);
    box.innerHTML = "";
    lyr.lit = -1;
    if (!has) return;
    box.classList.toggle("plain", !lyr.data.synced);
    lyr.data.lines.forEach(function (l) {
      box.appendChild(el("div", "ly-l" + (l.text ? "" : " gap"), l.text || ""));
    });
    tickLyrics(true);
  }
  function toggleLyrics() {
    lyrOn = !lyrOn;
    try { localStorage.setItem("krevon.music.lyrics", lyrOn ? "1" : "0"); } catch (e) {}
    paintLyrics();
  }
  function tickLyrics(force) {
    var s = document.getElementById("s-np");
    if (!lyr.data || !s || !s.classList.contains("on") || !s.classList.contains("lyr")) return;
    var box = document.getElementById("npx-lyr-lines");
    var panel = document.getElementById("npx-lyr");
    var now = nowTime();
    var rows = box.children;
    if (!rows.length) return;
    var target;
    if (lyr.data.synced) {
      var lit = -1;
      for (var i = 0; i < lyr.data.lines.length; i++) {
        var t0 = lyr.data.lines[i].t;
        if (t0 != null && t0 <= now + 0.15) lit = i; else if (t0 != null) break;
      }
      if (lit === lyr.lit && !force) return;
      if (lyr.lit >= 0 && rows[lyr.lit]) rows[lyr.lit].classList.remove("on");
      for (var j = 0; j < rows.length; j++) rows[j].classList.toggle("past", j < lit);
      lyr.lit = lit;
      if (lit >= 0) rows[lit].classList.add("on");
      var row = rows[Math.max(0, lit)];
      target = row.offsetTop + row.offsetHeight / 2 - panel.clientHeight / 2;
    } else {
      // Plain: roll from the first line to the last over the song.
      var frac = npClock.duration ? Math.min(1, now / npClock.duration) : 0;
      target = frac * Math.max(0, box.scrollHeight - panel.clientHeight * 0.6) - panel.clientHeight * 0.2;
    }
    box.style.transform = "translateY(" + (-Math.max(-panel.clientHeight / 2, target)) + "px)";
  }
  setInterval(function () { tickLyrics(false); }, 200);
  document.getElementById("np-btn").addEventListener("click", togglePause);
  function togglePause() { jpost("/player/music/pause"); }
  function musicPrev() { jpost("/player/music/prev"); }
  function musicNext() { jpost("/player/music/next"); }
  var shufOn = false, repMode = "off";
  var REP_NEXT = { off: "all", all: "one", one: "off" };
  // An episode has 15 seconds back and 30 on where a song has Shuffle and
  // Repeat.
  function episodePlaying() { return episodeOf(queue[npPos]) != null; }
  function nudge(seconds) {
    var d = npClock.duration || 0;
    if (!d) return;
    var to = Math.round(Math.max(0, Math.min(d - 3, nowTime() + seconds)));
    npClock = { time: to, at: Date.now(), paused: npClock.paused, duration: d };
    seekHold = Date.now();
    paintProgress();
    jpost("/player/music/seek/" + to);
  }
  function toggleShuffle() {
    if (episodePlaying()) { nudge(-15); return; }
    shufOn = !shufOn; paintShuffle();
    jpost("/player/music/shuffle", { on: shufOn });
  }
  function cycleRepeat() {
    if (episodePlaying()) { nudge(30); return; }
    repMode = REP_NEXT[repMode] || "off"; paintRepeat();
    jpost("/player/music/repeat", { mode: repMode });
  }
  function paintShuffle() {
    ["np-shuf", "npx-shuf"].forEach(function (id) {
      var e = document.getElementById(id);
      if (!e) return;
      if (episodePlaying()) { e.textContent = "−15"; e.classList.add("skip"); e.classList.remove("on"); return; }
      e.classList.remove("skip");
      setIco(e, "shuffle");
      e.classList.toggle("on", shufOn);
    });
  }
  function paintRepeat() {
    ["np-rep", "npx-rep"].forEach(function (id) {
      var e = document.getElementById(id);
      if (!e) return;
      if (episodePlaying()) { e.textContent = "+30"; e.classList.add("skip"); e.classList.remove("on"); return; }
      e.classList.remove("skip");
      setIco(e, repMode === "one" ? "repeat1" : "repeat");
      e.classList.toggle("on", repMode !== "off");
    });
  }
  // bar controls focusable for d-pad
  (function () {
    var ctr = document.querySelector("#bar .ctrls");
    var spans = ctr.querySelectorAll("span");
    setIco(spans[0], "prev"); setIco(spans[1], "next");
    setIco(document.getElementById("np-btn"), "pause");
    var shuf = document.getElementById("np-shuf");
    var rep = document.getElementById("np-rep");
    paintShuffle(); paintRepeat();
    var npOpen = document.getElementById("np-open");
    npOpen._a = function () { openNowPlaying(); };
    shuf.classList.add("fb"); shuf._a = toggleShuffle;
    spans[0].className = "fb"; spans[0]._a = musicPrev;
    var btn = document.getElementById("np-btn"); btn.classList.add("fb");
    btn._a = togglePause;
    spans[1].className = "fb"; spans[1]._a = musicNext;
    rep.classList.add("fb"); rep._a = cycleRepeat;
    [npOpen, shuf, spans[0], btn, spans[1], rep].forEach(function (e) {
      e._action = function () { e._a(); };
    });
  })();

  // The queue this page started (the player's number for it). A different
  // number playing = a queue handed over from elsewhere (a phone's "Play on
  // a TV", 2026-12-10): this page takes it and shows it On air.
  // `queueFor`: the phone's person, whose plays these are whoever is signed
  // in on this TV (2026-12-12: a queue pushed from one person's phone was
  // kept as the plays of the person signed in on the TV).
  var myQueueId = null, adopting = false, queueFor = "";
  async function adoptQueue(st) {
    if (adopting) return;
    adopting = true;
    try {
      var d = await jget("/player/music/queue");
      if (d && d.tracks && d.tracks.length) {
        queue = d.tracks.map(listTrack);
        myQueueId = d.queue_id;
        queueFor = d.person || "";
        npPos = (typeof st.pos === "number" && st.pos >= 0 && st.pos < queue.length) ? st.pos : 0;
        comingKey = null; comingUp = null;
        if (!document.getElementById("s-np").classList.contains("on")) openNowPlaying();
        else paintNowPlaying();
      } else {
        myQueueId = st.queue_id;              // nothing to show: don't ask again
      }
    } catch (e) {}
    adopting = false;
  }

  // Keep playing (2026-12-11): a queue that ended just stopped. When the
  // last song of a queue ends with repeat off, the server's radio gives
  // more like what was playing and it starts as the next queue. On unless
  // this TV turned it off (localStorage krevon.keepPlaying = "off").
  var endingQueue = false;      // the last song was near its end when last seen
  var idlePolls = 0;
  var radioAsked = 0;
  var saidPlayedPos = -1;
  function keepPlayingOn() {
    try { return localStorage.getItem("krevon.keepPlaying") !== "off"; } catch (e) { return true; }
  }
  function paintKeepPlaying() {
    var e = document.getElementById("npx-keep");
    if (e) e.classList.toggle("on", keepPlayingOn());
  }
  function toggleKeepPlaying() {
    var on = !keepPlayingOn();
    try { localStorage.setItem("krevon.keepPlaying", on ? "on" : "off"); } catch (e) {}
    paintKeepPlaying();
    toast(on ? "Keep playing is on: more like this when the queue ends"
             : "Keep playing is off: the music stops when the queue ends");
  }
  function radioTracks(got) {
    if (!got || !Array.isArray(got.tracks)) return [];
    return got.tracks.map(function (t) {
      return { path: t.path || t.realpath, title: t.track_title, artist: t.artist, album: t.album,
               art: t.art, entry_id: t.entry_id, duration: t.duration };
    });
  }
  async function keepGoing() {
    // A queue of episodes is not followed by a radio of songs.
    if (episodeOf(queue[queue.length - 1]) != null) return;
    if (Date.now() - radioAsked < 10000) return;
    radioAsked = Date.now();
    var ids = queue.map(function (t) { return t.entry_id; }).filter(function (i) { return i; });
    var q = "?limit=25&seed=" + ids.slice(-30).join(",") + "&exclude=" + ids.slice(-300).join(",");
    // More for the person whose queue this is (a phone's, or this TV's).
    var whose = queueFor;
    if (whose) q += "&person=" + encodeURIComponent(whose);
    var tracks = radioTracks(await jget("/library/music/radio" + q));
    if (!tracks.length) return;
    endingQueue = false;
    saidPlayedPos = -1;
    await play(tracks, 0, true, whose);
  }
  // A radio started by hand (2026-12-11; an artist's or an album's page,
  // as on the phone): songs like it, as the queue.
  async function startRadio(kind, ref) {
    toast("Starting a radio…");
    var got = null;
    try {
      got = await jget("/library/music/radio?limit=40&kind=" + kind + "&ref=" + encodeURIComponent(ref));
    } catch (e) {}
    var tracks = radioTracks(got);
    if (!tracks.length) { toast("Couldn't start a radio from this"); return; }
    endingQueue = false;
    saidPlayedPos = -1;
    await play(tracks, 0, true);
    toast(got.name || "Krevon radio");
  }
  function radioButton(kind, ref) {
    var b = el("button", "btn sec f", "Radio");
    b._action = function () { startRadio(kind, ref); };
    return b;
  }
  // Music asked for in words (2026-12-11; the search page's "Make a mix",
  // the server's /library/music/ask): "90s punk", "something mellow".
  function mixButton(words) {
    var b = el("button", "btn sec f", "Make a mix of “" + words + "”");
    var busy = false;
    b._action = async function () {
      if (busy) return;
      busy = true;
      toast("Making a mix…");
      var got = null, failed = false;
      try { got = await jget("/library/music/ask?limit=40&q=" + encodeURIComponent(words)); } catch (e) { failed = true; }
      busy = false;
      var tracks = radioTracks(got);
      if (!tracks.length) {
        toast(failed ? "Couldn't reach your Krevon server"
                     : "Nothing in your library fits that. Try a kind of music, a decade or an artist");
        return;
      }
      endingQueue = false;
      saidPlayedPos = -1;
      await play(tracks, 0, true);
      toast(got.name || "Krevon mix");
    };
    return b;
  }
  // Half of a song or 30 s heard: the server is told once, for this TV's
  // person (their radio and "Your most played" go by it).
  function sayPlayed(st) {
    var t = queue[npPos];
    if (!t || !t.entry_id || saidPlayedPos === npPos) return;
    var need = Math.min(30, Math.max(5, (st.duration || 0) / 2));
    if ((st.time || 0) < need) return;
    saidPlayedPos = npPos;
    jpost("/library/music/played", queueFor ? { entry_id: t.entry_id, person: queueFor } : { entry_id: t.entry_id });
  }

  // An episode's place, told to the server every 15 seconds of it and
  // when it is paused (the server takes one near its end as finished).
  var placeSaid = { id: null, at: 0, paused: false };
  function sayPlace(st) {
    var id = episodeOf(queue[npPos]);
    if (id == null) return;
    if (Date.now() < seekHold) return;                // not yet at where it starts
    var now = st.time || 0, paused = !!st.paused;
    if (placeSaid.id === id && Math.abs(now - placeSaid.at) < 15 && paused === placeSaid.paused) return;
    if (placeSaid.id !== id && now < 1) return;       // just opened: nothing to say yet
    placeSaid = { id: id, at: now, paused: paused };
    var body = { episode_id: id, position: now };
    if (queueFor) body.person = queueFor;
    jpost(POD + "/place", body);
  }

  async function pollStatus() {
    try {
      var st = await jget("/player/music/status");
      if (st && st.ok && st.idle) {
        // The queue ran out (its last song was ending when last seen).
        idlePolls += 1;
        if (endingQueue && idlePolls >= 2 && repMode === "off" && queue.length && keepPlayingOn()) {
          await keepGoing();
        }
      } else if (st && st.ok) {
        idlePolls = 0;
      }
      if (st && st.ok && !st.idle && typeof st.queue_id === "number" && st.queue_id &&
          st.queue_id !== myQueueId) {
        await adoptQueue(st);
      }
      // Nothing loaded for a while (the queue ended and nothing followed,
      // the music was stopped): the bar goes with the song.
      if (st && st.ok && st.idle && idlePolls >= 4 && queue.length && npPos >= 0 &&
          !document.getElementById("s-np").classList.contains("on")) {
        npPos = -1; syncBar();
      }
      if (st && st.ok && !st.idle) {
        if (Date.now() - seekHold > 1500) {
          npClock = { time: st.time || 0, at: Date.now(), paused: !!st.paused,
                      duration: st.duration || 0 };
        } else {
          npClock.paused = !!st.paused;
        }
        if (typeof st.pos === "number" && st.pos !== npPos &&
            st.pos >= 0 && st.pos < queue.length) {
          npPos = st.pos; paintNowPlaying();
        }
        paintProgress();
        var pIco = st.paused ? "play" : "pause";
        setIco(document.getElementById("np-btn"), pIco);
        var npxB = document.getElementById("npx-btn");
        if (npxB) setIco(npxB, pIco);
        var npS = document.getElementById("s-np");
        if (npS) npS.classList.toggle("paused", !!st.paused);
        comingUp = Array.isArray(st.upcoming) ? st.upcoming : null;
        paintComingUp();
        endingQueue = !!comingUp && comingUp.length === 0 && st.duration > 0 &&
                      st.time >= st.duration - 5;
        sayPlayed(st);
        sayPlace(st);
        if (typeof st.shuffle === "boolean" && st.shuffle !== shufOn) {
          shufOn = st.shuffle; paintShuffle();
        }
        if (typeof st.repeat === "string" && st.repeat !== repMode) {
          repMode = st.repeat; paintRepeat();
        }
      }
    } catch (e) {}
  }
  setInterval(pollStatus, 1000);

  // ---- clock ----------------------------------------------------------
  function tickClock() {
    var d = new Date(), h = d.getHours(), m = d.getMinutes();
    var ap = h >= 12 ? "PM" : "AM"; var hh = h % 12; if (hh === 0) hh = 12;
    document.getElementById("clock").textContent =
      hh + ":" + (m < 10 ? "0" : "") + m + " " + ap;
  }
  tickClock(); setInterval(tickClock, 15000);

  // ---- boot -----------------------------------------------------------
  function pushHome() { nav = [renderHome]; renderHome(); }
  // The library's ways in, in the header (2026-12-12; they were three tiles
  // at the foot of Home): Home, Artists, Albums, Playlists, from any page.
  (function () {
    var box = document.getElementById("hdr-nav");
    if (!box) return;
    [["home", "Home", function () { pushHome(); }],
     ["artists", "Artists", function () { nav = [renderHome]; openArtists(); }],
     ["albums", "Albums", function () { nav = [renderHome]; openAlbums(); }],
     ["playlists", "Playlists", function () { nav = [renderHome]; openPlaylists(); }],
     ["podcasts", "Podcasts", function () { nav = [renderHome]; openPodcasts(); }]].forEach(function (k, i) {
      var e = el("div", "hn", k[1]);
      e.dataset.k = k[0]; e.dataset.r = "-1"; e.dataset.c = i;
      e._action = k[2];
      box.appendChild(e);
    });
  })();
  // Header search icon: fill the glyph + wire it to open search.
  (function () {
    var hs = document.getElementById("hdr-search");
    if (!hs) return;
    setIco(hs.querySelector(".ico-s") || hs, "search");
    hs._action = function () { openSearch(); };
    // Who this TV's Music is for (profiles, 2026-12-10): beside Search, in
    // the header row; OK switches (the page starts over for them).
    if (window.KrevonProfile) {
      var hp = window.KrevonProfile.chip("f");
      hp.id = "hdr-person";
      hp.dataset.r = "-1";
      hp.dataset.c = "10";
      hp._action = function () { window.KrevonProfile.open(); };
      hs.parentNode.insertBefore(hp, hs.nextSibling);
    }
  })();
  // wrap navigations to maintain a simple back stack
  var _oa = openArtists, _oal = openAlbums, _oar = openArtist;
  var _opls = openPlaylists, _opl = openPlaylist;
  var _rs = runSearch;
  var _onp = openNowPlaying;
  // On air once in the way back, however often it is opened (a song
  // started from Coming up opened it again on top of itself).
  openNowPlaying = function () {
    if (nav[nav.length - 1] !== _onp) nav.push(_onp);
    return _onp();
  };
  var _oq = openQueue, _om = openMixes;
  openQueue = function () { nav.push(_oq); return _oq(); };
  // All mixes had no way back (it wasn't in the way back at all).
  openMixes = function (m) { nav.push(function () { _om(m); }); return _om(m); };
  openArtists = function () { nav.push(_oa); return _oa(); };
  openAlbums = function () { nav.push(_oal); return _oal(); };
  openArtist = function (n, f) {
    nav.push(function () { _oar(n, f); }); return _oar(n, f);
  };
  runSearch = function (q) {
    nav.push(function () { _rs(q); }); return _rs(q);
  };
  openPlaylists = function () { nav.push(_opls); return _opls(); };
  openPlaylist = function (id) {
    nav.push(function () { _opl(id); }); return _opl(id);
  };
  // The TV's person first (asked the first time), then their music.
  if (window.KrevonProfile) window.KrevonProfile.ready().then(pushHome); else pushHome();
})();
