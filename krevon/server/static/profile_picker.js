/* "Who's watching?" on a TV's TV Shows, Music and Movies (profiles,
   2026-12-10, docs/profiles-scope.md). A TV is set to a person the first
   time one of them opens, and keeps them until switched; everything else on
   the TV is the household's. The TV's own server knows its person
   (GET/PUT /player/profile) and its forwards carry them to the server, so a
   page only has to ask once and show who it is for.

   KrevonProfile.ready()      the TV's person; asks first if none is chosen
                              (null off a TV: nothing to ask)
   KrevonProfile.open()       the picker, to switch (the page starts over
                              for the new person)
   KrevonProfile.chip(cls)    an element showing who (the page places it)
*/
(function () {
  "use strict";
  var person = null, people = [], chips = [], styled = false;

  function api(method, body) {
    var opts = { method: method || "GET", credentials: "same-origin" };
    if (body) {
      opts.headers = { "Content-Type": "application/json" };
      opts.body = JSON.stringify(body);
    }
    return fetch("/player/profile", opts).then(function (r) {
      if (!r.ok) throw new Error("profile " + r.status);
      return r.json();
    });
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function style() {
    if (styled) return;
    styled = true;
    var css = [
      ".kp-veil{position:fixed;inset:0;z-index:9000;display:flex;flex-direction:column;align-items:center;",
      "justify-content:center;gap:5vh;background:rgba(9,13,24,.96);color:#eef2f8;",
      "font-family:Inter,system-ui,sans-serif}",
      ".kp-title{font-size:5.2vh;font-weight:800;letter-spacing:-.01em}",
      ".kp-row{display:flex;gap:4.4vh;flex-wrap:wrap;justify-content:center;max-width:90vw}",
      ".kp-who{display:flex;flex-direction:column;align-items:center;gap:1.8vh;width:17vh;",
      "transition:transform .15s ease}",
      ".kp-face{width:15vh;height:15vh;border-radius:50%;display:flex;align-items:center;justify-content:center;",
      "font-size:6.4vh;font-weight:800;color:#061122;box-shadow:0 0 0 .5vh transparent;transition:box-shadow .15s ease}",
      ".kp-name{font-size:2.6vh;font-weight:600;color:#97a0b3;max-width:17vh;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
      ".kp-who.on{transform:scale(1.08)}",
      ".kp-who.on .kp-face{box-shadow:0 0 0 .55vh #eef2f8}",
      ".kp-who.on .kp-name{color:#eef2f8}",
      ".kp-hint{font-size:2vh;color:#97a0b3}",
      ".kp-chip{display:inline-flex;align-items:center;gap:.9vh;white-space:nowrap}",
      ".kp-dot{width:2.6vh;height:2.6vh;border-radius:50%;display:inline-flex;align-items:center;",
      "justify-content:center;font-size:1.5vh;font-weight:800;color:#061122}"
    ].join("");
    var s = document.createElement("style");
    s.textContent = css +
      ".kp-face,.kp-dot{position:relative;overflow:hidden}" +
      ".kp-photo{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;border-radius:50%}";
    document.head.appendChild(s);
  }

  /* A person's photo, or their initial in their colour until they have
     given one. A photo that won't load leaves the initial showing. */
  function inside(p) {
    var initial = esc((p.name || "?").charAt(0).toUpperCase());
    if (!p.photo) return initial;
    return '<span class="kp-initial">' + initial + '</span>' +
      '<img class="kp-photo" src="' + esc(p.photo) + '" alt="" ' +
      'onload="this.previousSibling.style.display=\'none\'" onerror="this.remove()">';
  }

  function face(p) {
    return '<span class="kp-dot" style="background:' + esc(p.colour) + '">' + inside(p) + "</span>";
  }

  function paintChips() {
    chips.forEach(function (c) {
      if (!person) { c.style.display = "none"; return; }
      c.style.display = "";
      c.innerHTML = face(person) + "<span>" + esc(person.name) + "</span>";
    });
  }

  /* The picker. canLeave: Back closes it without a change (switching);
     the first time there is nothing to go back to. */
  function picker(canLeave) {
    style();
    return new Promise(function (resolve) {
      var at = Math.max(0, people.findIndex(function (p) { return person && p.id === person.id; }));
      var veil = document.createElement("div");
      veil.className = "kp-veil";
      veil.innerHTML = '<div class="kp-title">Who’s watching?</div><div class="kp-row"></div>' +
        '<div class="kp-hint">◀ ▶ to choose · OK</div>';
      var row = veil.querySelector(".kp-row");
      people.forEach(function (p, i) {
        var d = document.createElement("div");
        d.className = "kp-who";
        d.innerHTML = '<div class="kp-face" style="background:' + esc(p.colour) + '">' +
          inside(p) + '</div><div class="kp-name">' + esc(p.name) + "</div>";
        d.addEventListener("click", function () { at = i; choose(); });
        row.appendChild(d);
      });
      function paint() {
        Array.prototype.forEach.call(row.children, function (d, i) { d.classList.toggle("on", i === at); });
      }
      function close(result) {
        window.removeEventListener("keydown", onKey, true);
        veil.remove();
        resolve(result);
      }
      function choose() {
        var p = people[at];
        if (!p) return;
        api("PUT", { id: p.id }).then(function (r) {
          var was = person && person.id;
          person = r.profile || p;
          paintChips();
          close({ person: person, changed: was !== person.id });
        }).catch(function () { close({ person: person, changed: false }); });
      }
      function onKey(e) {
        // The picker has the remote while it is up.
        e.preventDefault();
        e.stopImmediatePropagation();
        var k = e.key;
        if (k === "ArrowLeft") { at = Math.max(0, at - 1); paint(); }
        else if (k === "ArrowRight") { at = Math.min(people.length - 1, at + 1); paint(); }
        else if (k === "Enter" || k === " ") choose();
        else if ((k === "Escape" || k === "Backspace") && canLeave) close({ person: person, changed: false });
      }
      window.addEventListener("keydown", onKey, true);
      document.body.appendChild(veil);
      paint();
    });
  }

  var readyOnce = null;
  function ready() {
    if (readyOnce) return readyOnce;
    readyOnce = api("GET").then(function (r) {
      people = r.profiles || [];
      person = r.profile || null;
      if (person || !people.length) { paintChips(); return person; }
      if (people.length === 1) {
        // One person in the house: theirs, nothing to ask.
        return api("PUT", { id: people[0].id }).then(function (x) {
          person = x.profile || people[0];
          paintChips();
          return person;
        });
      }
      return picker(false).then(function (res) { return res.person; });
    }).catch(function () { return null; });   // not on a TV (or an older one)
    return readyOnce;
  }

  function open() {
    return ready().then(function () {
      if (!people.length) return;
      return picker(true).then(function (res) {
        // Another person: the page starts over with their rows.
        if (res.changed) location.reload();
      });
    });
  }

  function chip(cls) {
    style();
    var c = document.createElement("span");
    c.className = "kp-chip" + (cls ? " " + cls : "");
    c.style.display = "none";
    c.title = "Switch profile";
    c.addEventListener("click", function () { open(); });
    chips.push(c);
    paintChips();
    return c;
  }

  window.KrevonProfile = { ready: ready, open: open, chip: chip };
})();
