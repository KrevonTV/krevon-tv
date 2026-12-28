/* Help beside the page (2026-12-09): a "?" next to a setting opens a panel
   on the right with what the setting does, and a link to the guide on
   krevon.tv when there is one. Pages keep one short line per setting; the
   longer explanation lives here (help_topics.js) and in the website's
   guides, not in paragraphs on the page.

     <script src="/static/help_panel.js"></script>
     <script src="/static/help_topics.js"></script>
     ... krevonHelp.button('ppv', 'Pay-Per-View') ...   → the "?" button
     ... or any element with data-help="ppv" opens it.

   A topic: {title, body: [paragraph HTML, ...], guide: {url, label}}.
   The text is ours (help_topics.js), never a server's or a user's. */
(function () {
  if (window.krevonHelp) return;
  const topics = {};
  let panel = null, shade = null, lastFocus = null;

  const CSS = `
    button.kh-q { -webkit-appearance:none; appearance:none; display:inline-flex; align-items:center; justify-content:center;
      width:1.35em; height:1.35em; margin-left:0.45em; padding:0;
      border-radius:50%; border:1px solid var(--p-border-strong, rgba(255,255,255,0.25));
      background:transparent; color:var(--p-text-muted, #9aa4b2);
      font:600 0.78em/1 inherit; cursor:pointer; vertical-align:middle; }
    button.kh-q:hover, button.kh-q:focus-visible { color:var(--p-text, #fff);
      border-color:var(--p-accent, #4a90e2); outline:none; }
    .kh-shade { position:fixed; inset:0; background:rgba(0,0,0,0.35);
      opacity:0; pointer-events:none; transition:opacity .18s; z-index:1000; }
    .kh-shade.on { opacity:1; pointer-events:auto; }
    .kh-panel { position:fixed; top:0; right:0; bottom:0; width:min(420px, 92vw);
      background:var(--p-surface-solid, var(--p-bg, #0e1624));
      border-left:1px solid var(--p-border, rgba(255,255,255,0.1));
      box-shadow:-12px 0 32px rgba(0,0,0,0.35);
      transform:translateX(100%); transition:transform .2s ease; z-index:1001;
      display:flex; flex-direction:column; }
    .kh-panel.on { transform:none; }
    .kh-head { display:flex; align-items:center; gap:0.6em;
      padding:1.1em 1.2em 0.8em; border-bottom:1px solid var(--p-border, rgba(255,255,255,0.1)); }
    .kh-head h2 { flex:1; margin:0; font-size:1.1em; }
    .kh-close { background:none; border:0; color:var(--p-text-muted, #9aa4b2);
      font-size:1.4em; line-height:1; cursor:pointer; padding:0.1em 0.3em; }
    .kh-close:hover { color:var(--p-text, #fff); }
    .kh-body { padding:1em 1.2em; overflow-y:auto; line-height:1.5; font-size:0.95em; }
    .kh-body p { margin:0 0 0.9em; }
    .kh-guide { display:inline-block; margin-top:0.3em; }
  `;

  // The "?" buttons are on the page before the panel is ever opened.
  (function addStyle() {
    const style = document.createElement('style');
    style.textContent = CSS;
    (document.head || document.documentElement).appendChild(style);
  })();

  function build() {
    if (panel) return;
    shade = document.createElement('div');
    shade.className = 'kh-shade';
    shade.addEventListener('click', close);
    panel = document.createElement('aside');
    panel.className = 'kh-panel';
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-modal', 'false');
    panel.setAttribute('aria-labelledby', 'kh-title');
    panel.innerHTML = `
      <div class="kh-head"><h2 id="kh-title"></h2>
        <button type="button" class="kh-close" aria-label="Close help">&times;</button></div>
      <div class="kh-body"></div>`;
    panel.querySelector('.kh-close').addEventListener('click', close);
    document.body.appendChild(shade);
    document.body.appendChild(panel);
  }

  function open(id) {
    const t = topics[id];
    if (!t) return;
    build();
    lastFocus = document.activeElement;
    panel.querySelector('#kh-title').textContent = t.title || '';
    const paras = (t.body || []).map(p => `<p>${p}</p>`).join('');
    // The guides on krevon.tv: a link the user clicks, never fetched by the page.
    const path = t.guide && /^\/[\w\/-]*$/.test(t.guide.url || '') ? t.guide.url : '';
    const guide = path
      ? `<a class="kh-guide" href="https://krevon.tv${path}" target="_blank" rel="noopener">${esc(t.guide.label || 'Read the guide')} &rarr;</a>`
      : '';
    panel.querySelector('.kh-body').innerHTML = paras + guide;
    shade.classList.add('on');
    panel.classList.add('on');
    panel.querySelector('.kh-close').focus();
  }

  function close() {
    if (!panel) return;
    panel.classList.remove('on');
    shade.classList.remove('on');
    if (lastFocus && lastFocus.focus) lastFocus.focus();
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g,
      c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  }

  document.addEventListener('click', e => {
    const b = e.target.closest && e.target.closest('[data-help]');
    if (!b) return;
    e.preventDefault();
    open(b.getAttribute('data-help'));
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && panel && panel.classList.contains('on')) close();
  });

  window.krevonHelp = {
    register(more) { Object.assign(topics, more || {}); },
    has(id) { return !!topics[id]; },
    open, close,
    /** The "?" button for topic `id` (empty when there is no such topic). */
    button(id, label) {
      if (!topics[id]) return '';
      return `<button type="button" class="kh-q" data-help="${esc(id)}"
                aria-label="About ${esc(label || topics[id].title)}"
                title="About ${esc(label || topics[id].title)}">?</button>`;
    },
  };
})();
